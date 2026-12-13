# Appy 4.5 PR 4: whiteboard capture. Implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** "Grab the whiteboard (for Fifi)" starts a background job. It takes a clean still from Dummy's workbench camera, straightens and cleans the board, has Gemma transcribe it to JSON, draws the diagrams, files a note and tasks on the desk, puts it all on the tablet, makes it copyable, and says one line when it's done. If the camera is still on the board 15 minutes later, Appy says so once.

**Architecture:** A new package `whiteboard/`: `frames.py` (getting frames: Dummy's `?raw=1&full=1`, else Appy's own camera, lent by presence), `board.py` (pure OpenCV: sharpness, the board check, corners, warp, cleanup, crops, same-view), `read.py` (the vision side call, to-do sorting, the Markdown), `job.py` (the `Whiteboard`: one job at a time, the pipeline, delivering, the reminder), `lines.py` (the turns Appy is given). `tools.py` gets the `whiteboard(project?)` tool and a forced route; `main.py` gets the source `"whiteboard"` (never stale, waits behind Tudor's turn, said in focus mode). The Mac's desk learns a multi-line note `body`.

**Tech Stack:** Python 3, OpenCV + NumPy (already dependencies), httpx (already), `taste.llm.JsonLLM` (gains image input), PR 1's `tablet.store`/`tablet.mermaid`/`tablet.clipboard`.

**Spec:** `docs/superpowers/specs/2026-12-12-vision-design.md`, "Piece 4" and the PR 4 row of "Order of work". PR 1's plan (`2026-12-12-vision-1-tablet.md`, "Interfaces later PRs use").

## Global Constraints

- Off switch `APPY_WHITEBOARD=0`: no job object, no tool schema, no forced route.
- Frames: Dummy's `GET http://127.0.0.1:8080/frame.jpg?raw=1&full=1` (JPEG q92, 1920×1080; 503 without a frame). A reply narrower than **1280 px** is the old server's preview: the job stops with "Dummy's camera only gives me a small preview; Dummy's server needs updating for whiteboard stills." Appy's own capture only when Dummy's server doesn't answer at all.
- ~3 frames over ~1 s, keep the sharpest by Laplacian variance.
- Gemma side call: `reasoning_effort: "none"`, `max_tokens` 1500, timeout 60 s, JSON `{is_whiteboard, title, lines[], todos[], diagrams[{caption, mermaid, box}], unreadable[]}`. Copy exactly; unreadable never guessed.
- Diagrams through `Diagrams` (one model fix); a failure shows the cropped photo of that area captioned "couldn't turn this into a diagram".
- Desk: one note "Whiteboard, 12 Dec: <title>" with the Markdown (fenced Mermaid) as its body, to-dos as tasks, in the named project or General when none named or unknown. Filing is code, never the model.
- Photo kept at `~/.local/share/appy/whiteboard/<YYYY-MM-DD>-<6 hex>.jpg` (and `.md` beside it).
- Tablet: one group (kind `whiteboard`): diagrams, failed crops, the text, the cleaned photo on top.
- Result line: self-started source `"whiteboard"`, never stale, waits behind Tudor's turn, said in focus mode too. Talk-only.
- Reminder after **15 min**, once: "Camera's still on the whiteboard, by the way."
- Tests never open a camera, Dummy, the Mac, Chrome or the tablet.

## Decisions made here (Tudor away; noted for review)

1. **Multi-line desk notes need a Mac change.** `/desk/add` flattens text to one line (max 500). The Mac's `Desk.add` gains an optional `body` for `kind: note`: its lines go indented (4 spaces) under the note's line, so the file stays one note per `- date · text` line, desk search finds the board's words, and `desk read notes` shows the body. The answer carries `body_lines`. An old Mac ignores `body` (pydantic drops unknown fields): Appy sees no `body_lines`, files just the line, and says the full text is on the laptop (the `.md` next to the photo). Tudor deploys `appy_memory` (README step).
2. **To-dos by code rules, no second model call.** Lines with an open checkbox (`[ ]`, `☐`, `□`), a `TODO`/`todo:`/`to do:` lead, an upper-case `TODO` anywhere, or a bullet under a "TODO"/"To do"/"To-dos" heading, merged with whatever the model put in `todos`. Ticked boxes are not to-dos. A text-only call can come after T1 if real boards need it.
3. **Diagram areas come from the model** (`box`, percent of the straightened image); a missing or silly box crops nothing and shows the whole cleaned photo with the caption.
4. **The "camera still on the board" check uses frames only.** Dummy's pose health is only pushed to its UI clients over `/poll`/`/ws` (registering as one has side effects in Dummy's server), so it isn't used. After 15 min, every minute (up to 2 h): a preview frame (Dummy's `?raw=1`, else presence's bench camera, else a quick own grab); "still on the board" = it passes the board check **and** its thumbnail correlates ≥ 0.6 with the capture's. No frame: nothing said. Only while Tudor is in the room and not in focus mode (a nudge he didn't ask for).
5. **Own capture borrows presence's bench camera** (`BenchCamera.lend()`): presence lets go, Appy opens it at 1920×1080 MJPG, lets exposure settle ~1.5 s, takes 3 frames over 1 s, closes it; presence reopens at 640×480 on its next read. Presence treats the gap as a blind bench camera (harmless). Without presence, Appy opens the bench camera found by `find_cameras`.
6. **"Waits behind Tudor's turn":** a `"whiteboard"` turn coming off the queue while Tudor has a turn queued, or started speaking in the last 20 s, is put back after 1 s.
7. **Result turn text** includes the board's title and up to ~800 characters of its lines (quoted, "don't read it out"), so "what was on it?" works; it's logged as `presence` (memory leaves Appy's own prompts out).

## Interfaces (exact)

```python
# whiteboard/board.py
def sharpness(img) -> float                              # Laplacian variance of the grey image
def sharpest(frames: list) -> tuple[ndarray, list[float]]
def board_region(img) -> ndarray | None                  # 4x2 float32 corners, or None
def looks_like_board(img) -> bool                        # a large bright low-colour region
def straighten(img, quad: ndarray | None) -> ndarray     # warp; whole frame when None
def clean(img) -> ndarray                                # divide by blurred background, normalise
def crop(img, box) -> ndarray | None                     # box [l, t, r, b] percent, padded 3 %
def same_view(a, b) -> float                             # thumbnail correlation -1..1
def to_jpeg(img, quality=90) -> bytes

# whiteboard/frames.py
class CaptureError(Exception)                             # str: a line for Tudor
DUMMY_FULL, DUMMY_PREVIEW, MIN_WIDTH = ..., ..., 1280
class Camera:
    def __init__(self, fetch=fetch, bench=lambda: None, find_device=..., grab_device=grab_device,
                 sleep=time.sleep): ...
    def grab(self) -> list[ndarray]                       # raises CaptureError
    def preview(self) -> ndarray | None
def grab_device(device: str, n=3, span=1.0, warmup=1.5, size=(1920, 1080)) -> list[ndarray]
# presence/cameras.py: BenchCamera.lend() -> contextmanager yielding the device, or None in "dummy" mode
# presence/hub.py: Hub.bench_camera() -> BenchCamera | None

# whiteboard/read.py
READ_SCHEMA; READ_PROMPT
def read_board(llm, jpeg: bytes, timeout=60.0) -> dict    # normalised JSON; raises LLMError
def sort_todos(lines: list[str], model_todos: list[str]) -> list[str]
def markdown(reading: dict, todos, diagrams: list[dict], day: date, photo: str | None) -> str
def note_title(title: str, day: date) -> str              # "Whiteboard, 12 Dec: <title>"

# taste/llm.py: JsonLLM.complete_json(prompt, schema, timeout=None, images: list[bytes] | None = None)

# whiteboard/job.py
class Whiteboard:
    def __init__(self, camera, llm, diagrams, *, store_dir: Path, tablet=None, desk=None,
                 copyable=None, queue=None, present=lambda: True, mode=lambda: "banter",
                 resolve_project=lambda name: None, clock=time.monotonic, today=date.today,
                 run=threading.Thread-starter, timer=...): ...
    def start(self, project: str | None = None) -> str     # the tool's JSON, returns at once
    def process(self, frames) -> Capture                   # the pure pipeline (used by dev check)
    def busy(self) -> bool
    def stop(self) -> None
# whiteboard/lines.py: result_turn(outcome: dict) -> str; problem_turn(text) -> str; REMINDER_TURN
# whiteboard/__init__.py: build(env=os.environ, **kw) -> Whiteboard | None; DATA
# desk_view.DeskView.file_note(text, body, project, said) -> str
# tools.py: WHITEBOARD_TOOL_SCHEMAS, set_whiteboard, whiteboard(project=None), whiteboard_call(text),
#           project_slug(name) -> str | None
# main.py: NEVER_STALE = ("whiteboard",); self_started_waits(pending: list[str], talking_since, now) -> bool
```

## Review Focus

- A second "grab the whiteboard" while one runs: "still reading the last one", no second thread. (Task 5)
- The Mac or Chrome down mid-job: the job still ends with a said line (never silent), the photo kept. (Task 5)
- An old Dummy server (640 px) and an old Mac (no `body_lines`): plain lines saying what to update. (Tasks 2, 5)
- The forced route must not fire on "show the last whiteboard on the tablet", "the board is fried", "what was on the whiteboard?". (Task 6)
- A `whiteboard` turn queued while Tudor's own turn waits must come after it, and never be dropped as stale. (Task 7)

---

### Task 1: Board image steps (`whiteboard/board.py`)

**Files:** Create `whiteboard/__init__.py` (docstring only for now), `whiteboard/board.py`; Test `tests/test_whiteboard_board.py`.

- [ ] Failing tests on synthetic images made with cv2 (a grey wall, a white quad with dark strokes in perspective, a glare gradient): `sharpest` picks the unblurred one of three; `board_region` finds the quad's corners within 3 % of the frame; `looks_like_board` true for the board, false for a dark cluttered frame and a plain colourful frame; `straighten` returns an upright rectangle with the board's aspect within 10 %, and the frame unchanged with `None`; `clean` turns a glare gradient background to ≥ 235 everywhere while strokes stay < 120; `crop` with `[10, 10, 50, 50]` gives ~43 % of each side (3 % padding), None for an empty box; `same_view(a, a) > 0.95`, a different scene < 0.5.
- [ ] Run `.venv python -m unittest tests.test_whiteboard_board`: fails.
- [ ] Implement. Board mask: HSV saturation < 70 and value above the frame's Otsu threshold, closed with a 15 px kernel; the largest contour ≥ 15 % of the frame; `approxPolyDP` at 2 % of the perimeter for 4 convex corners (else the contour's `minAreaRect`, if it fills ≥ 80 % of its box). Clean: background = Gaussian blur (σ = max side / 40) of a 15 px dilation; `img / bg * 255`, then stretch each channel so its 1st percentile → 0 (white stays 255).
- [ ] Run: passes. Commit `feat(whiteboard): straighten and clean a whiteboard photo`.

### Task 2: Frames (`whiteboard/frames.py`, presence lends its camera)

**Files:** Create `whiteboard/frames.py`; Modify `presence/cameras.py` (`BenchCamera.lend`), `presence/hub.py` (`bench_camera`), `presence/watcher.py` (`camera(name)`); Test `tests/test_whiteboard_frames.py`, `tests/test_presence_cameras.py`.

- [ ] Failing tests: Dummy answering three 1920-wide JPEGs → 3 frames, `fetch` called with `DUMMY_FULL`, sleeps total ≈ 1 s; a 640-wide reply → `CaptureError` with "only gives me a small preview" and "needs updating"; 503 → `CaptureError` "isn't sending frames"; Dummy down + a fake bench camera → `grab_device` called with the lent device; Dummy down, no presence camera, `find_device` None → "can't find the workbench camera"; `grab_device` with a fake `VideoCapture` sets MJPG 1920×1080, discards the warm-up, returns 3 frames; frames narrower than 1280 → CaptureError naming the size. `BenchCamera.lend()` in own mode releases the cap, `read()` gives None while lent, `poll()` doesn't reopen; after it the next read reopens at 640×480; in "dummy" mode it yields None. `preview()`: Dummy's `?raw=1` frame; Dummy down → the bench camera's `read()`.
- [ ] Run: fail. Implement. Run: pass.
- [ ] Commit `feat(whiteboard): full-resolution stills from Dummy or Appy's own camera`.

### Task 3: Reading the board (`whiteboard/read.py`, images in `JsonLLM`)

**Files:** Create `whiteboard/read.py`; Modify `taste/llm.py`; Test `tests/test_whiteboard_read.py`, `tests/test_taste_llm.py` (or the existing JsonLLM tests' file).

- [ ] Failing tests: `complete_json(..., images=[b"x"])` sends a user content list `[{"type": "text"}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,eA=="}}]`, text-only stays a plain string; `read_board` passes `timeout=60` and returns the JSON with missing keys filled, non-strings dropped, Mermaid fences stripped; `sort_todos`: `["- [ ] order PLA", "[x] done thing", "TODO: fix wrist", "To do:", "- buy tape", "Notes", "fix servo TODO"]` with model `["order PLA"]` → `["order PLA", "fix wrist", "buy tape", "fix servo"]`; `markdown` has the H1 `Whiteboard, 12 Dec: Fifi plan`, lines, `## To-dos` with `- [ ]`, a fenced ```mermaid block per drawn diagram, "couldn't turn this into a diagram" for a failed one (its source in a plain ``` block), `## Unreadable`, and the photo path.
- [ ] Run: fail. Implement (prompt per the spec, schema strict, `box` an array of numbers). Run: pass.
- [ ] Commit `feat(whiteboard): Gemma reads the board into JSON; to-dos by code rules`.

### Task 4: Multi-line desk notes (Mac side and laptop side)

**Files:** Modify `appy_memory/desk.py` (`add(..., body=None)`, `read` shows note bodies), `appy_memory/desk_files.py` (`parse_notes(text, with_body=False)`), `appy_memory/server.py` (`DeskAddBody.body`), `desk_view.py` (`file_note`); Test `tests/test_desk.py`, `tests/test_desk_files.py`, `tests/test_desk_view.py`.

- [ ] Failing tests: `add("note", "Whiteboard, 12 Dec: x", body="a\n\n```mermaid\nflowchart LR\n```")` writes the line then each body line indented 4 spaces (blank lines empty), returns `body_lines == 5`; a body on a task → 400 "only a note takes a body"; a body over 20000 chars → 400; `parse_notes` unchanged by default (the card), `with_body=True` gives `body`; `read(project, "notes")` includes the body under its line; search finds a body word; a later note appends after the body. `DeskView.file_note` sends `kind=note, text, body, project` and posts one `desk_committed`.
- [ ] Run: fail. Implement. Run: pass.
- [ ] Commit `feat(desk): a note can carry a multi-line body (whiteboards)`.

### Task 5: The job (`whiteboard/job.py`, `lines.py`, `build`)

**Files:** Create `whiteboard/job.py`, `whiteboard/lines.py`; fill `whiteboard/__init__.py`; Modify `tablet/mermaid.py` (`Diagrams.draw_src(src) -> tuple[bytes | None, str]`, `draw` uses it); Test `tests/test_whiteboard_job.py`, `tests/test_tablet_mermaid.py`.

- [ ] Failing tests (fake camera, llm, diagrams, desk, tablet store in a temp dir, copyable, queue; `run` runs inline): `start("fifi")` returns `{"started": true, ...}` at once; while busy → `{"busy": true}` with "still reading"; a good board → desk gets one `file_note` (project "fifi", text "Whiteboard, 12 Dec: …", body with the Mermaid) and one task per to-do; the photo and `.md` saved as `<date>-<6 hex>`; the tablet store's `latest("whiteboard")` is the cleaned photo, its group holds text + diagram items, shown once; `copyable.offer(markdown, "whiteboard")`; the queue gets `("whiteboard", <turn naming 2 to-dos, 1 diagram, Fifi, the tablet>)`; unknown project → General; `is_whiteboard: false` or the board check failing → the turn "I don't see the board. Is the camera turned?" and no filing; a `CaptureError` → its line; the model failing → "couldn't read it" turn, photo still kept; an old Mac (no `body_lines`) → the turn says the full text is on the laptop; desk unreachable → the turn says it wasn't filed, the tablet still shows it; the reminder: after 15 min with the same view and the board check → `REMINDER_TURN` queued once; a moved camera → nothing, timer stops; `APPY_WHITEBOARD=0` → `build` gives None. `Diagrams.draw_src` returns the fixed source after a fix.
- [ ] Run: fail. Implement. Run: pass.
- [ ] Commit `feat(whiteboard): the background job: read, draw, file, show, say`.

### Task 6: The tool and its forced route (`tools.py`)

**Files:** Modify `tools.py`; Test `tests/test_whiteboard_tools.py`.

- [ ] Failing tests: schema `whiteboard` with optional `project`; `whiteboard()` without a job → `{"error": "Whiteboard capture is off."}`; with a fake → passes `project_slug(project)`; `project_slug("Fifi")` → `"fifi"` with desk projects set, unknown → None; `whiteboard_call` fires for "grab the whiteboard", "Appy, read the whiteboard for fifi" (pinned project `fifi`), "can you capture the white board", "what's on the whiteboard?"; not for "show the last whiteboard on the tablet", "put the whiteboard on the tablet", "the board is fried", "what was on the whiteboard?"; `forced_call` returns it before desk routes and only while a job is set.
- [ ] Run: fail. Implement. Run: pass.
- [ ] Commit `feat(whiteboard): the whiteboard tool and its forced route`.

### Task 7: Wiring (`main.py`) and the live check

**Files:** Modify `main.py`; Create `dev/check_whiteboard.py`; Test `tests/test_whiteboard_wiring.py`.

- [ ] Failing tests: `"whiteboard" in main.SELF_STARTED`, in `TALK_ONLY` and `NEVER_STALE`; the other sources' stale rule unchanged; `self_started_waits(["voice"], None, t)` true, `([], t-5, t)` true, `([], t-30, t)` false, `([], None, t)` false; the source shows in `main.main`'s stale check (`source not in NEVER_STALE`).
- [ ] Implement: build after the tablet and desk; `Camera(bench=presence.bench_camera)`; `JsonLLM(..., max_tokens=1500)`; `tablet.diagrams` or a new `Diagrams`; queue, present, mode; `tools.set_whiteboard`; schemas; `whiteboard.stop()` in `finally`; the requeue with `threading.Timer(1.0, ...)`; a `talking` stamp on speech start, cleared on discard and when his turn is taken.
- [ ] `dev/check_whiteboard.py [IMAGE] [--out DIR] [--synthetic]`: runs `Whiteboard.process` against the real Mac (no desk, no tablet, no queue), prints the JSON, to-dos, timings, and saves straight/clean/diagram/crop images and the Markdown. `--synthetic` draws the test board (script font, three colours, a box diagram, perspective, glare).
- [ ] Run both full suites: pass. Run the check on the synthetic board. Commit `feat(whiteboard): wired into the brain; dev/check_whiteboard.py`.

### Task 8: Docs

**Files:** Modify `README.md` ("Whiteboard" section: what to say, `APPY_WHITEBOARD`, Dummy's `full=1` and the preview fallback, own capture, files, the Mac deploy step, the reminder), `CLAUDE.md` (one line), `docs/whats-new-4.5.md` (PR 4 heading). No protocol change (no new UI message).

- [ ] Write; run both suites; commit `docs(whiteboard): README, what's new`.

## As built (notes for review)

- **Diagram boxes are asked in thousandths (0-1000)**, not percent: Gemma answered in its own
  0-1000 scale even when asked for percent (live, 12 Dec). `read._box` turns them into percent.
- **To-dos:** for lines the model transcribed, only the code rules decide (it called a plain
  "- ask Mia ..." bullet a to-do); its own picks count only for text on no line.
- **Live fixes from `dev/check_whiteboard.py`:** the checkbox came back as U+001A (now asked as
  ASCII `[ ]`, and a leading control character is read as a box: the model then wrote `□`);
  box labels repeated as lines are dropped.
- **The synthetic board** uses URW's Z003 (Zapf Chancery) through OpenCV 5's `FontFace`: OpenCV
  5 draws its Hershey "script" font as a plain sans.
- **The board check** needs the bright region to be solid (≥ 0.8 of its hull): Dummy's real
  bench (white table, black mat; live preview frame) passed the size test but scores ~0.5.
- **Tool schema:** 378 characters of JSON (~100 tokens).
- `Diagrams.draw_src` was added to PR 1's `tablet/mermaid.py` (the desk gets the fixed source).
- Not verified live: a real board (T1, needs Tudor), Appy's own 1080p grab of the bench camera
  (Dummy's server was running; not to be stopped), the desk filing against the Mac (dry run only;
  the body needs `appy_memory` deployed), the tablet showing the group, Klipper.

### Review fixes

- **Merged `feat/vision-tablet`** (its review fixes). `tablet/mermaid.py` conflicted (both sides
  made `draw_src`); the tablet's side is taken. The job gives all of a capture's diagrams one
  `SHOW_BUDGET_S` deadline (`draw_src(src, deadline)`, the same budget a tablet `show()` gets);
  past it, or with `MermaidUnavailable`, no fix is asked for and the crop is shown.
- **Forced route:** the verb must take the board itself (`grab|read|capture|scan|snap|save|file|
  transcribe|photograph|shoot|copy down|write up|note down` + optional "a photo/picture/snapshot
  of" + optional determiner + whiteboard; `take` only with "a picture of"; `get` is gone), and
  desk/reminder words (remind, task, to-do, buy, order, need, new, bigger, clean, wipe, replace,
  tomorrow, tonight, later) keep it off, so "remind me at 5 to read the whiteboard" and "file a
  task to clean the whiteboard" reach `desk_call`.
- **Tasks in the line:** `result_turn` goes by the filed count: all, "N of M to-dos as tasks (the
  rest didn't file; they're in the note)", or, with none filed, the to-dos are in the note only.
- **To-dos:** under a TODO / "To do:" heading a section that starts with a plain line takes plain
  lines until a blank or heading-like line (`#...`, ends in ":", all caps, one capitalised word);
  a bulleted section still ends at the first plain line. "(todo)" marks a line. The model's pick
  is kept for a line in a TODO section or marked "(todo)" (this replaces the "only the code
  rules decide" note above for those lines); a plain list without a heading still gives none.
- **Tablet in the line:** `_show` gives a reason like `_file` ("it's off" / "couldn't show it").

### Real test (T1) fixes

T1 was run on real 1920×1080 stills from Dummy's camera (kept out of git): the board, with an
aluminium frame, hangs on a light grey wall tilted ~20°, 503×342 px in the frame (~9% of it),
beside a blown-out window, a person, a poster and a lamp. Its writing is ~10 px high: too small
to read from there, so "couldn't read most of it" is the right outcome. The tests reproduce it
with a synthetic scene (`tests/test_whiteboard_board.light_wall`).

- **The cheap check is no longer the gate.** On T1 the bright-region mask held only the window
  (17%, solidity 0.71); the board is as grey as the wall (V ~100-136 vs ~108-149), so no
  brightness threshold separates it. `board.find_board` tries the bright region (now refusing a
  region mostly at full white: a window passed every other test in the synthetic scene), then
  the **edges** way: Canny (20/60) at 960 wide, gaps closed (5, 9 px), the largest closed outline
  whose hull is 2-90% of the frame, filled ≥ 0.85, four convex corners, aspect ≤ 3, and inside
  colourless, not dark and ≥ 60% one tone (the poster fails on colour, a screen on darkness).
  It finds the T1 board on all four saved frames in ~20 ms.
- **Then the model:** with no local find, `read.locate_board` asks Gemma on the whole frame
  (1280 wide, reasoning off) for `is_whiteboard` and the box. Asked for `[left, top, right,
  bottom]` it answered in its own detection order `[top, left, bottom, right]` (T1, 6 of 6), so
  the box's edges are **named** (`{top, left, bottom, right}`), which came back right. The read
  prompt's diagram boxes kept the list: there the model followed the asked order (synthetic
  board, box matches the drawn diagram). `board.in_box` pads the box 8% a side and looks for the
  frame inside (an outline ≥ 30% of the box) to straighten; else the padded box is cut out.
  Only the model says "no board"; if the side call fails, the whole frame is read as before. A
  local find that the read calls no board (a window, a sheet of paper) gets one locate and a
  second read.
- **The read sees the board alone** (straightened or cut out), never the whole frame when the
  board is found. The Mac's time per image was the same for 300 to 1920 px wide crops (~2.2 s
  for a one-word answer), i.e. the server feeds the vision encoder a fixed size; so no local
  upscale of a small crop.
- **The reminder** goes by `same_view` alone: a board only the model found isn't found in a
  640-wide preview.
- **Mostly unreadable** (`read.mostly_unreadable`): a line is unreadable when ≥ 50% of its words
  are placeholders (`[?]`, `???`, `[-]`, `[unreadable]`, `[box]`: the model wrote all of these on
  live runs; `[unreadable]`/`[illegible]` in a line become `[?]`), a diagram when ≥ 50% of its
  labels are placeholders, empty or only "box"/"text". The board is mostly unreadable when ≥ 60%
  (`MOSTLY_UNREADABLE`) of its parts (lines, diagrams, and each part the model lists as
  unreadable) are, or ≥ 40% (`SMALL_BOARD_UNREADABLE`) on a board under 1000 px wide
  (`SMALL_BOARD_PX`): on one T1 run the model made up labels ("Router Core", "Control Plane")
  while listing "text inside boxes and labels" as unreadable, half its parts. Then: no desk note,
  no tasks, nothing to copy; the photo is kept and shown on the tablet ("couldn't read most of
  it"); the line gives the board's width in pixels and "the camera's too far, move it closer"
  (else glare, faint marker or blur). A read that runs past its token limit on a board under
  `SMALL_BOARD_PX` (one T1 run: line after line of `[?]`) counts as all unreadable (`LLMCutOff`,
  new in `taste/llm.py`); on a larger board it stays a failed read.
  Deviation: the spec example says "≥ 60% of lines"; the listed unreadable parts and diagrams
  count too, and small boards have the lower bar, because of the made-up labels.
- **Unreadable diagrams** aren't drawn (no fix asked): the photo crop shows, "couldn't read this
  diagram", the desk note says so without the Mermaid, and the line counts them apart.
  Deviation: "mostly" (≥ 50% of labels) rather than "all", as `A["box"] --> B["???"]` helps
  nobody either.
- **Live results** (`dev/check_whiteboard.py`, the real Mac, 12 Dec):

  | input | found by | board | locate | read | total | outcome |
  |---|---|---|---|---|---|---|
  | t1/full.jpg | edges | 503×342 | - | 5.6 s | 6.6 s | mostly unreadable (made-up labels, small-board bar) |
  | t1/full.jpg --crop-from-model | model (+frame) | 507×341 | 2.6 s | 8.1 s | 10.7 s | mostly unreadable; diagram "couldn't read" |
  | t1/live/full-1.jpg | edges | 503×342 | - | 10.4 s | 10.5 s | mostly unreadable; diagram "couldn't read" |
  | t1/live/full-1.jpg --crop-from-model | model (+frame) | 507×338 | 2.5 s | 7.4 s | 10.9 s | mostly unreadable |
  | --synthetic | bright | 1468×819 | - | 5.7 s | 6.9 s | exact: 6 lines, 2 to-dos, diagram drawn |
  | --synthetic --crop-from-model | model (+frame) | 1470×820 | 2.5 s | 8.3 s | 11.9 s | exact |

  The model path adds ~2.5 s (the locate call). An earlier run of t1/live/full-1.jpg
  --crop-from-model ran past the read's 1500 tokens; that's what the `LLMCutOff` rule handles.
