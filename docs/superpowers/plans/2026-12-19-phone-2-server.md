# Phone v1, PR 2: the phone server in Appy's brain — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A paired phone on the tailnet can send Appy a photo (whiteboard or anything) with words, have its speech transcribed by the laptop's Whisper, and get Appy's reply back as text and, optionally, his Kokoro voice. The laptop doesn't speak. Every photo, and every original uploaded AirDrop-style, is saved in `~/Pictures/Appy/`.

**Architecture:** A new package `phone/`. `media.py` handles the WAV and JPEG bytes. `hub.py` (`Phone`) holds pairing, the outbox and long-poll, the audio store, and the three send modes. `server.py` is a stdlib HTTP server on the tailnet address, port 8005, with a guard. `turns.py` defines `PhoneTurn` and runs one turn silently. `voice.py` is the "pair the phone" route. `main.py` builds it, starts it, and handles a new `phone` source on `turn_queue`. `whiteboard/job.py` gets `start_with(frame, …)` for a photo that didn't come from a camera. `hearing.Ear` gets a locked public `recognize`. `look.describe` gets a `prompt` parameter. The overlay marks phone lines with a `from: "phone"` transcript field.

**Tech Stack:** Python 3 stdlib (`http.server`, `wave`, `base64`, `ipaddress`, `subprocess`), numpy, OpenCV, the existing `tablet.pairing.Pairing`; Rust for the transcript field.

**Spec:** `docs/superpowers/specs/2026-12-19-phone-app-design.md` (sections "The laptop side: `phone/`" and Goals 3–7).

## Global Constraints

- Port **8005**. Bound **only** to the laptop's Tailscale IPv4 (from `tailscale status --json`), or to `APPY_PHONE_HOST` when set. Never `0.0.0.0`. `APPY_PHONE=0` turns it off. No Tailscale → off, logged once, Appy runs on.
- Every route but `POST /api/phone/pair` needs `Authorization: Bearer <token>`, the audio route included. Tokens come from `tablet.pairing.Pairing` with `~/.local/share/appy/phone-devices.json`.
- `Host` must be the tailnet IP, the MagicDNS host name or its full DNS name, with or without `:8005`. Peers must be in `100.64.0.0/10` (Tailscale) or loopback.
- Body caps (the JSON body, base64 included): `send` 8 MB, `hear` 2 MB, `upload` 35 MB (a 25 MB file), `pair` 4 KB. Every POST is `application/json`. The photo and audio travel base64 inside it (**plan decision**, replacing the spec's multipart: one parser, the tablet's JSON-only rule).
- Hearing input: 16 kHz mono 16-bit PCM WAV, at most 30 s. Voice output: 24 kHz mono 16-bit WAV, kept 10 min.
- Long-poll waits 25 s. The outbox keeps the last 50 messages.
- **Every photo from the phone is saved in `~/Pictures/Appy/` (`APPY_PHONE_PHOTOS` overrides), and Appy never deletes from it.** Camera shots (whiteboard and photo modes) are saved as `YYYY-MM-DD HH.MM.SS.jpg`. Uploads keep their own cleaned name. A taken name gets ` (2)`, ` (3)`… Uploads run no turn and say nothing.
- A phone turn: `speak_aloud=False`, no `presence.heard()`, no `activity.hint()`, no robots router, no hearing workaround, no ready-made code routes. Every tool is allowed (`act=True`, normal `forced_call`). A whiteboard result turn is `act=False` like today's.
- Version `jv4.6.1`. PROTOCOL.md documents the transcript's `from` field. CLAUDE.md gets a "Phone" paragraph.
- Tests never touch the real Tailscale, Whisper, Kokoro, model, camera or Mac.

## Review Focus

1. **A reply that comes between two long-polls:** it must still reach the phone (`since` is a message number, not a time). → Task 3 `test_wait_returns_what_came_between_polls`.
2. **A silent or empty recording:** `{"text": ""}`, not an error and not a turn. → Task 2 `test_hear_silence_is_empty`.
3. **A bad body** (not JSON, bad base64, a WAV at 44.1 kHz or stereo, over the cap): 400 or 413, with the server still serving. → Task 4 `test_bad_bodies`.
4. **The model failing on a phone turn:** the phone gets an `error` message ("Appy couldn't answer that"), never silence. → Task 5 `test_a_failed_turn_tells_the_phone`.
5. **A whiteboard photo while a job is running:** the phone gets "Still reading the last one." at once. → Task 3 `test_whiteboard_busy`.
6. **An upload named like a path or a taken name** (`../../.bashrc.jpg`, two `IMG_0001.jpg`): saved inside the folder under a safe name and never overwriting. → Task 3 `test_upload_names`.

---

### Task 1: The pieces it reuses — `Ear.recognize`, `look.describe(prompt=)`, `Whiteboard.start_with`

**Files:**
- Modify: `hearing.py` (`Ear.recognize`, a class-level `_asr_lock = threading.Lock()`; `_transcribe` calls `recognize`)
- Modify: `look.py` (`describe(..., prompt: str = PROMPT)`)
- Modify: `whiteboard/job.py` (`start_with`, `_job` / `_capture` take optional frames and `done`)
- Test: `tests/test_hearing.py`, `tests/test_look.py`, `tests/test_whiteboard_job.py`

**Interfaces:**
- Produces: `Ear.recognize(audio: np.ndarray) -> str | None`: `_recognize` under `_asr_lock`. Safe from any thread.
- Produces: `look.describe(client, model, jpeg: bytes, what: str, app: str | None, prompt: str = PROMPT) -> str`. It raises `LookError` as before.
- Produces: `Whiteboard.start_with(frame: np.ndarray, project: str | None, done: Callable[[str], None]) -> bool`. It returns False when busy and starts nothing. When it runs, the job uses `[frame]` instead of `camera.grab()`, calls `done(turn)` instead of `queue(SOURCE, turn)`, **skips `_watch_board`**, and still files the result, shows it on the tablet, offers "copy that" and sends the card (PR 1).

- [ ] **Step 1: Write the failing tests**

```python
# test_hearing.py (Ear.__new__ + fake asr, as the file already does)
def test_recognize_is_serialised(self):
    # two threads calling ear.recognize while the fake transcribe sleeps 0.05 s and records
    # entry/exit: no overlap
# test_look.py
def test_describe_takes_another_prompt(self):
    # fake client records messages; describe(..., prompt="PHOTO {what}{app}") sends "PHOTO " + what
# test_whiteboard_job.py
def test_start_with_a_phone_photo(self):
    wb = self.make(camera=FakeCamera(raise_on_grab=True))   # the camera is never used
    said = []
    self.assertTrue(wb.start_with(board_frame(), "fifi", said.append))
    self.assertEqual(self.queued, [])                        # not a self-started turn
    self.assertIn("filed under Fifi", said[0])
    self.assertEqual(self.timers.pending, [])                # no "camera's still on the board"
    self.assertEqual(len(self.cards), 1)
def test_start_with_while_busy(self):
    # a held run (as test_one_job_at_a_time) -> start_with returns False, done never called
def test_start_with_not_a_board(self):
    # NOT_A_BOARD reading -> done gets the problem_turn(NOT_A_BOARD) line
```

(`board_frame()` is whatever `test_a_good_board_end_to_end`'s `FakeCamera` returns. Factor it out if needed.)

- [ ] **Step 2: Run them and check they fail.** Run: `.venv/bin/python -m unittest tests.test_hearing tests.test_look tests.test_whiteboard_job -v`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** the three signatures above. `start_with` shares `start`'s busy lock.
- [ ] **Step 4: Run them and check they pass**, plus the whole suite: `.venv/bin/python -m unittest discover -s tests -t .`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: recognize, describe and whiteboard entry points for the phone"`.

### Task 2: `phone/media.py`, the bytes

**Files:**
- Create: `phone/__init__.py` (empty for now), `phone/media.py`
- Test: `tests/test_phone_media.py`

**Interfaces:**
- Produces: `class MediaError(ValueError)`.
- Produces: `decode_wav(data: bytes) -> np.ndarray`: float32 in [-1, 1]. It raises `MediaError` unless the WAV is 16000 Hz, mono and 16-bit, and at most 30 s.
- Produces: `encode_wav(samples: np.ndarray, rate: int = 24000) -> bytes`: 16-bit mono, clipped.
- Produces: `decode_jpeg(data: bytes) -> np.ndarray`: BGR. It raises `MediaError` for anything `cv2.imdecode` can't read.
- Produces: `b64(field: object, cap: int) -> bytes`. It raises `MediaError` for a non-string, bad base64 or a decoded size over `cap`.
- Produces: `is_silent(audio: np.ndarray) -> bool`: mean absolute value < 0.004 (the ear's own threshold).
- Produces: `image_kind(data: bytes) -> str | None`: `"jpg"`, `"png"`, `"heic"`, `"webp"`, `"gif"` from the magic bytes, else None.

- [ ] **Step 1: Write the failing tests:** `test_wav_round_trip` (encode at 16 kHz, decode back within 1/32768), `test_wav_wrong_format` (44100 Hz, stereo and 8-bit each raise `MediaError`), `test_wav_too_long` (30.5 s raises), `test_jpeg_garbage`, `test_b64_cap_and_garbage`, `test_hear_silence_is_empty` (zeros → `is_silent` True), `test_image_kind` (a JPEG, a PNG, an `ftypheic` box, a RIFF/WEBP header, GIF89a → each kind; text bytes → None).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_phone_media -v`. Expected: FAIL (no module).
- [ ] **Step 3: Implement** with stdlib `wave`, `base64.b64decode(validate=True)` and `cv2.imdecode`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(phone): WAV, JPEG and base64 helpers"`.

### Task 3: `phone/hub.py` and `phone/turns.py`, the phone's side of Appy

**Files:**
- Create: `phone/hub.py`, `phone/turns.py`
- Test: `tests/test_phone_hub.py`

**Interfaces:**
- Produces (`turns.py`): `@dataclass PhoneTurn: kind: Literal["user", "result"]; text: str; id: str; thread: str; voice: bool`.
- Produces (`turns.py`): `photo_message(description: str | None, words: str) -> str`.
  - With a description: `"[Tudor sent a photo from his phone: {description}]"`.
  - With None: `"[Tudor sent a photo from his phone, but it couldn't be made out]"`.
  - Followed by `"\n\n" + words` when `words.strip()` isn't empty.
- Produces (`turns.py`): `PHOTO_PROMPT`: `look.PROMPT`'s rules for a photo taken with Tudor's phone (what it shows, visible text quoted exactly, "too small or blurry to read" said, never guessed, at most 80 words, no preamble). It has no `{what}` / `{app}` beyond what `describe` formats in.
- Produces (`hub.py`):
  ```python
  class Phone:
      def __init__(self, *, pairing, submit: Callable[[PhoneTurn], None],
                   recognize: Callable[[np.ndarray], str | None],
                   describe: Callable[[bytes], str],          # raises on failure
                   render: Callable[[str], np.ndarray] | None, # Kokoro, 24 kHz float32
                   whiteboard=None,                            # has start_with (Task 1)
                   projects: Callable[[], list[dict] | None] = lambda: None,
                   photos_dir: Path, run: Callable = _thread, clock=time.monotonic,
                   now: Callable[[], datetime] = datetime.now)
      def new_pairing_code(self) -> str
      def pair(self, code, name) -> str                       # token; PairingError
      def device(self, token) -> dict | None
      def hear(self, wav: bytes) -> str                       # "" when silent or nothing heard; MediaError
      def send(self, meta: dict, photo: bytes | None) -> str  # the message id; ValueError on bad meta
      def reply(self, turn: PhoneTurn, text: str) -> None     # "" -> an error message
      def wait(self, since: int, timeout: float = 25.0) -> list[dict]
      def audio(self, msg_id: str) -> bytes | None
      def project_list(self) -> list[dict]                    # [{"slug": None, "title": "General"}, ...]
      def upload(self, name: str, data: bytes) -> str         # the saved file name; MediaError when it isn't an image
      def start(self, host: str, port: int) -> bool
      def stop(self) -> None
  ```
- Outbox message: `{"n": int, "id": str, "thread": str, "kind": "status" | "reply" | "error", "text": str, "audio": str | None}`. `audio` is `/api/phone/audio/<id>.wav` when a voice was rendered.
- `send` meta: `{"mode": "whiteboard" | "photo" | "text", "project": str | None, "text": str, "voice": bool, "thread": str}`.
  - **whiteboard:** needs a photo. Posts status "Reading the board…". Then `whiteboard.start_with(frame, project, done)`, where `done` submits `PhoneTurn("result", turn, …)`. When busy, it posts status "Still reading the last one." and nothing else. With no whiteboard, it posts error "The whiteboard reader is off."
  - **photo:** needs a photo. Posts status "Looking…". On a `run` thread: `describe` (on exception, `None`), then submits `PhoneTurn("user", photo_message(desc, text), …)`.
  - **whiteboard and photo:** the JPEG is saved in `photos_dir` first, as `YYYY-MM-DD HH.MM.SS.jpg` from `now()`.
- `upload`:
  - The name is cleaned to its base name. Only `[A-Za-z0-9 ._()-]` is kept, at most 100 characters, and a leading dot is dropped.
  - The name must end in `.jpg`, `.jpeg`, `.png`, `.heic`, `.heif`, `.webp` or `.gif`, any case. Otherwise the extension comes from the magic bytes. Bytes that are none of those raise `MediaError`.
  - An empty name becomes the timestamp. A taken name gets ` (2)`.
  - The write goes to a `.part` file and is then renamed.
  - **text:** needs non-empty text. Submits `PhoneTurn("user", text, …)`.
- `reply`: on a `run` thread. When `turn.voice` and `render` are set, it renders, `encode_wav`s and stores the audio for 10 min, then posts `reply`. Render failing still posts the text, with `audio: None`.

- [ ] **Step 1: Write the failing tests** (fakes for everything; `run=lambda fn, *a: fn(*a)`)

```python
def test_text_mode_submits_a_user_turn(self)
def test_photo_mode_describes_then_submits(self):
    # submitted text == photo_message("a cat on a bench", "what's this?"); a status "Looking…" first
def test_photo_mode_describe_failing_still_submits(self):   # "couldn't be made out"
def test_photo_mode_keeps_only_50_photos(self)
def test_whiteboard_mode_starts_the_job(self):  # start_with got the decoded frame and "fifi"; done -> a "result" PhoneTurn
def test_whiteboard_busy(self):                 # start_with -> False: status "Still reading the last one."
def test_bad_meta(self):                        # unknown mode, photo mode without photo, text mode with "" -> ValueError
def test_reply_with_voice_has_audio(self):      # render called once; audio(id) is a WAV; message audio URL set
def test_reply_without_voice_has_none(self)
def test_render_failing_still_replies(self)
def test_empty_reply_is_an_error(self)          # kind "error", text "Appy couldn't answer that."
def test_wait_returns_what_came_between_polls(self):  # post 3, wait(since=1) -> n 2 and 3
def test_wait_times_out_empty(self)             # wait(since=last, timeout=0.05) -> []
def test_outbox_keeps_50(self)
def test_audio_expires_after_10_minutes(self)   # clock moved 601 s -> audio(id) is None
def test_hear(self):  # recognize gets the decoded array; None -> ""; silence -> "" without calling recognize
def test_project_list(self):  # projects() [{slug:"fifi",title:"Fifi",...}] -> General first; None -> just General
def test_camera_shots_are_saved_in_the_folder(self):  # photo and whiteboard modes -> "2026-12-19 14.02.05.jpg" in photos_dir
def test_upload_saves_the_original(self):  # bytes unchanged; name kept; no turn submitted, no outbox message
def test_upload_names(self):  # "../../etc/x.jpg" -> "x.jpg"; ".hidden.png" -> "hidden.png"; "" -> timestamp + kind; taken -> "x (2).jpg"
def test_upload_not_an_image(self):  # b"hello" named "a.txt" -> MediaError, nothing written
def test_nothing_is_ever_pruned(self):  # 60 shots -> 60 files
```

- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_phone_hub -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `turns.py` and `hub.py` (outbox under a `threading.Condition`, as `tablet/hub.py`'s long-poll).
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(phone): the hub — send modes, replies, long-poll, audio"`.

### Task 4: `phone/server.py`, HTTP on the tailnet

**Files:**
- Create: `phone/server.py`. Modify `phone/__init__.py` (`PORT = 8005`, `tailnet_self(run=subprocess.run) -> dict | None`, `build(env=os.environ, **kwargs) -> Phone | None`).
- Test: `tests/test_phone_server.py`

**Interfaces:**
- Produces: `tailnet_self()` → `{"ip": "100.x.y.z", "names": {"yeyeye", "yeyeye.<tailnet>.ts.net"}}` from `tailscale status --json` (`Self.TailscaleIPs` (first IPv4), `Self.HostName`, `Self.DNSName` without its trailing dot). None when the command fails or Tailscale is stopped.
- Produces: `guard(method: str, path: str, peer: str, host: str, allowed_hosts: set[str], content_type: str | None, authed: bool) -> tuple[int, str] | None`.
- Produces: `serve(phone: Phone, host: str, port: int, allowed_hosts: set[str]) -> ThreadingHTTPServer`.
- Routes:

| Route | Body | Answer |
|---|---|---|
| `POST /api/phone/pair` | `{code, name}` | `{token}` / 403 `{error}` |
| `GET /api/phone/projects` | — | `{projects: [...]}` |
| `POST /api/phone/hear` | `{audio: b64 WAV}` | `{text}` |
| `POST /api/phone/send` | meta fields + `photo: b64 JPEG \| null` | `{id}` |
| `GET /api/phone/wait?since=N` | — | `{messages: [...], last: N}` |
| `GET /api/phone/audio/<id>.wav` | — | `audio/wav` / 404 |
| `POST /api/phone/upload` | `{name, data: b64}` | `{saved}` / 400 not an image / 413 |

- [ ] **Step 1: Write the failing tests:** `guard` as a pure function, then a real server on `127.0.0.1:0` with a fake `Phone`.

```python
def test_guard(self):
    # peer 8.8.8.8 -> 403; peer 192.168.0.5 -> 403; peer 100.101.1.2 ok; 127.0.0.1 ok
    # host "evil.com" -> 403; "100.105.113.82:8005", "yeyeye", "yeyeye.tail1.ts.net:8005" ok
    # not authed: every path 401 except POST /api/phone/pair; "/api/phone/../x" -> 404
    # POST with text/plain -> 415
def test_pair_then_use_the_token(self)
def test_wrong_token_is_401(self)
def test_bad_bodies(self):  # not JSON, bad base64, a 44.1 kHz WAV -> 400; 9 MB send -> 413; then a good request still works
def test_audio_needs_the_token_and_404s_when_gone(self)
def test_upload_route(self):  # a 1 MB PNG -> {saved}; 36 MB body -> 413; not an image -> 400
def test_wait_long_polls(self)  # a message posted 0.1 s after the request starts comes back in that response
def test_build_off_without_tailscale(self):  # tailnet_self -> None and no APPY_PHONE_HOST -> build(...) is None, one log line
def test_build_off_switch(self)              # APPY_PHONE=0 -> None
def test_tailnet_self_parses_status_json(self)  # fixture JSON -> ip and both names
```

- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_phone_server -v`. Expected: FAIL.
- [ ] **Step 3: Implement**, modelled on `tablet/server.py` (`ThreadingHTTPServer`, `daemon_threads`, a `Content-Length` check before reading). `Phone.start(host, port)` calls `serve` with the names from `build`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(phone): the HTTP server on the tailnet"`.

### Task 5: Wiring into `main.py`: "pair the phone", the `phone` source, the overlay line

**Files:**
- Create: `phone/voice.py` (`route(text: str, phone) -> tuple[str, str] | None`)
- Modify: `phone/turns.py` (`run_phone_turn`)
- Modify: `main.py`, `ui_bridge.py` (`transcript(text, is_final=True, origin: str | None = None)` → adds `"from": origin`), `PROTOCOL.md`
- Modify: `appy-ui/src/protocol.rs` (the `BackendEvent::Transcript { text, is_final }` variant gets `#[serde(default, rename = "from")] origin: Option<String>`), `appy-ui/src/chat.rs` and `events.rs` (a user bubble with a small "from the phone" header when `origin == Some("phone")`)
- Test: `tests/test_phone_turns.py`, `tests/test_phone_wiring.py` (source checks, as `tests/test_whiteboard_wiring.py`), `tests/test_protocol.py`, Rust parse test

**Interfaces:**
- Consumes: `Phone` (Task 3), `PhoneTurn`.
- Produces: `phone/voice.py`'s `route`. "pair the phone" / "pair my phone" / "phone pairing code" (with `tablet/voice.py`'s `_LEAD` / `_END`) gives `(f"The phone code is {spoken_code(code)}. It works for five minutes.", "happy")`. Anything else gives None. Checked in `main.py` before `tablet_route`, through `say_ready` (it's said at the laptop, where he is when pairing).
- Produces: `run_phone_turn(turn: PhoneTurn, *, agent, stamp: str, hint: str, effort: str, force, log_user: Callable[[str, str], None], reply: Callable[[PhoneTurn, str], None]) -> None`:
  - `user`: `log_user(turn.text, "phone")`, `agent.run_turn(turn.text, hint=hint, stamp=stamp, effort=effort, force=force, act=True, speak_aloud=False)`.
  - `result`: `log_user(turn.text, "presence")`, `agent.run_turn(turn.text, hint=hint, stamp=stamp, effort=effort, force=None, act=False, speak_aloud=False)`.
  - Then `reply(turn, agent.last_reply() if agent.last_turn_ok else "")`. An exception from `run_turn` also replies `""`.
- `main.py`:
  - Build the phone after the whiteboard: `phone_pkg.build(pairing=Pairing(PHONE_DEVICES), submit=lambda t: turn_queue.put(("phone", t)), recognize=ear.recognize, describe=lambda jpeg: look_pkg.describe(client, model, jpeg, "photo", None, prompt=PHOTO_PROMPT), render=speaker.render, whiteboard=board_job, photos_dir=Path(os.getenv("APPY_PHONE_PHOTOS", "").strip() or Path.home() / "Pictures/Appy"), projects=desk_client.projects if desk_client else lambda: None)`. Start it where the tablet starts. Stop it in the `finally`.
  - At the top of the loop, `if source == "phone":`
    - `ui.transcript(<his words, or "(photo)">, origin="phone")` for `user` turns;
    - `turn_times["user"]` is set for `user` turns only;
    - `turn_started()`, `status.begin_turn(queued=False)`;
    - `run_phone_turn(...)` with `stamp=tools.turn_stamp(...)`, `hint=address.join(titles.pick(tools.current_mode(), False))`, `force=tools.forced_call(text, agent.recent_tools)` for `user`;
    - `turn_done()`, `agent.maybe_compact()`, `continue`.
  - `self_started_waits` counts a pending `"phone"` like `"voice"` and `"text"`.

- [ ] **Step 1: Write the failing tests**

```python
# test_phone_turns.py, with a fake agent recording run_turn kwargs
def test_user_turn_is_silent_and_acts(self):   # speak_aloud False, act True, force passed, logged "phone"
def test_result_turn_only_talks(self):         # act False, force None, logged "presence"
def test_a_failed_turn_tells_the_phone(self):  # last_turn_ok False -> reply(turn, ""); run_turn raising -> reply(turn, "")
# test_phone_voice.py
def test_pair_the_phone(self):  # "pair the phone", "Appy, pair my phone please", "give me a phone pairing code" -> code line;
                                 # "pair the tablet" -> None (the tablet's route keeps it)
# test_phone_wiring.py (inspect.getsource(main.main))
def test_wiring(self):
    # 'if source == "phone":' present; "speak_aloud" not passed True there; "phone_route(" before "tablet_route(";
    # "phone.stop()" in the finally; main.self_started_waits(["phone"], None, 100.0) is True
# test_protocol.py
def test_transcript_from_field(self):  # protocol.rs's Transcript variant has `rename = "from"`; ui.transcript(..., origin="phone") emits "from": "phone"
# protocol.rs
#[test] fn parses_transcript_from_the_phone()  // {"type":"transcript","text":"hi","is_final":true,"from":"phone"} -> origin Some("phone"); without "from" -> None
```

- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_phone_turns tests.test_phone_voice tests.test_phone_wiring tests.test_protocol -v` and `cd appy-ui && cargo test`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** as specified.
- [ ] **Step 4: Run the full suites.** Run: `.venv/bin/python -m unittest discover -s tests -t .` and `cd appy-ui && cargo test`. Expected: all PASS.
- [ ] **Step 5: Live check from the laptop** (no phone yet). Start Appy and say "pair the phone". Then run `curl` against `http://<tailnet ip>:8005`: pair, `send` with `mode: "text"`, `wait`, and `voice: true` then fetch the audio and play it with `aplay`. The overlay shows a "from the phone" bubble, and the laptop stays silent. Send a whiteboard photo taken earlier (`~/.local/share/appy/whiteboard/*.jpg`) in whiteboard mode: the card from PR 1 pops out, and the reply arrives via `wait`.
- [ ] **Step 6: Commit** `git commit -m "feat(phone): pair the phone and run phone turns silently"`.

### Task 6: Version and notes

**Files:** `VERSION` (`jv4.6.1`), `WHATS_NEW.md`, `CLAUDE.md` (a "Phone" paragraph listing `phone/`'s files like the Tablet paragraph does, and "Tests never touch the real Tailscale, Whisper, Kokoro or phone"), `.env.example` (`APPY_PHONE`, `APPY_PHONE_HOST`, `APPY_PHONE_PHOTOS` with one comment line each), `README.md` (the diagram gains the phone → `phone/` :8005 arrow).

- [ ] **Step 1:** Edit them. Run `.venv/bin/python -m unittest tests.test_startup tests.test_launcher -v`. Expected: PASS.
- [ ] **Step 2: Commit** `git commit -am "chore: jv4.6.1, Appy on the phone (server side)"`.
