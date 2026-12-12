# Appy 4.5 PR 1: the tablet as Appy's screen. Implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Appy owns the workbench tablet. It serves the tablet's page on the LAN (pairing, HOME with the DUMMY and APPY tiles, SHOWN, NOTES with measurement requests), sends things to it (`show_on_tablet`, with Mermaid diagrams drawn on the laptop), and hands notes typed there to the laptop (a copyable overlay bubble, "copy that" via Klipper, a note for the model on the next turn).

**Architecture:** A new package `tablet/` in the brain. A stdlib `ThreadingHTTPServer` on port 8003 (started by `main.py`) serves the ES5 page and a small JSON API, guarded so only `/tablet*` and `/api/tablet/*` answer LAN clients. One `Tablet` object (the hub) holds the shown-items store, the notes, the requests, pairing, Appy's state and a version feed the page long-polls. `main.py` wires the hub to the overlay (`note` message), the agent (a note for the next turn), voice routes (pair, copy) and self-started turns (a request arrived).

**Tech Stack:** Python 3 stdlib (`http.server`, `json`, `hashlib`, `secrets`), OpenCV (already a dependency) for image resizing, jeepney (already a dependency) for Klipper, `@mermaid-js/mermaid-cli` with the system Chrome (project-local npm install), ES5 for the page with `node --test` for its logic, Rust/GTK4 for the overlay bubble.

**Spec:** `docs/superpowers/specs/2026-12-12-vision-design.md`, "Piece 1" and the PR 1 row of "Order of work".

## Global Constraints

- Port **8003**; `APPY_TABLET=0` turns the whole thing off (no server, no tool, no routes).
- Only `/tablet`, `/tablet/*` and `/api/tablet/*` answer non-loopback clients; everything else is loopback-only. `/api/tablet/*` (except `/api/tablet/pair`) needs a paired cookie over the LAN.
- Pairing: a 6-digit code, 300 s, one use, 5 wrong tries; a long-lived cookie (10 years, `Max-Age` and `Expires`).
- Page: ES5 only (no `fetch`, WebSocket, modules, `let`/`const`, arrow functions…), text only as text nodes (no `innerHTML`), 1024×600, ATLAS's CSS rules (no flex/grid/transitions/rgba).
- SHOWN keeps the last **20** items; images ≤ **2048 px wide, JPEG q85**; text is Markdown rendered on the laptop.
- Data: `~/.local/share/appy/shown/`, `~/.local/share/appy/tablet-notes.jsonl`, `~/.local/share/appy/tablet-requests.json`, `~/.local/share/appy/tablet-devices.json` (root configurable for tests).
- Mermaid: `mmdc` with `/usr/bin/google-chrome`; puppeteer never downloads Chrome. One retry with the error sent back to the model; then the block is shown as text with "couldn't draw this diagram".
- `appy-request --wait` blocks at most **9 min**.
- New UI message `note` goes in `PROTOCOL.md`, `appy-ui/src/protocol.rs` and `tests/test_protocol.py`.
- The system prompt never changes after startup: the note reaches the model as a bracketed line on the next turn.
- Tests never touch the real tablet, Klipper/D-Bus, Chrome, the Mac or Dummy.

## Decisions made here (Tudor was away; noted for review)

1. **Server: stdlib `ThreadingHTTPServer`, not FastAPI.** Long-polling blocks a thread on a `threading.Condition`; callers on any thread bump the version without an event loop. No new dependency.
2. **Bind `0.0.0.0:8003`** (`APPY_TABLET_HOST` overrides). The guard judges a request by its peer address. ATLAS bound only the home LAN address; here the guard plus pairing keep a foreign network out, and the binding stays simple.
3. **Offline page: an HTML5 AppCache manifest** (`/tablet/appy.appcache`). Android 4.2's browser has no service workers; with `Cache-Control: no-cache` alone a dead server shows an error page instead of the cached one. The manifest's comment carries a hash of the assets, so a changed page updates.
4. **Text items are sent as blocks, not HTML.** "Markdown rendered to plain HTML on the laptop" became Markdown parsed on the laptop into a list of blocks (`h`, `p`, `li`, `code`, `quote`, `img`) with inline runs (bold, italic, code). The page builds DOM from them with text nodes only, which keeps ATLAS rule 6. No Markdown library is needed.
5. **"Pair the tablet" and "copy that" are code routes in `main.py`,** as presence's bye is: the action runs in code and a ready-made line is said and recorded (`Agent.record_said`), with no model round and no tool schema. "copy that" only counts when something copyable arrived in the last 15 min (it's also a plain "OK"); "copy my last note" always counts.
6. **"Kept" vs "shown".** The store can keep an item without putting it on the tablet (`show=False`), so PR 2's screenshots are stored but only shown when asked (`show_on_tablet("last_look")`).
7. **The note for the model** uses a new `Agent.note_for_next_turn(line)`, which rides on the next message and stays in the history like memory notes. The `hint=` argument is removed after the turn, and "what did I just write?" needs it kept.
8. **HOME on the APPY screen is a plain tap.** ATLAS's hold-or-double-tap guarded the arm UI. Appy's page has no STOP button to miss.
9. **The request line** is a new self-started source `"tablet"` (talk-only, stale rule as usual). It is queued only while presence has Tudor in the room and not in focus mode.

## Interfaces later PRs use (exact)

```python
# tablet/store.py
class ShownStore:
    def __init__(self, root: Path, on_change: Callable[[], None] | None = None): ...
    def add_image(self, kind: str, image: bytes | str | Path, caption: str = "",
                  show: bool = True, group: str | None = None) -> dict: ...
    def add_text(self, kind: str, markdown: str, caption: str = "", show: bool = True,
                 group: str | None = None,
                 draw: Callable[[str], bytes | None] | None = None) -> dict: ...
    def latest(self, kind: str) -> dict | None: ...           # newest kept item of that kind
    def show(self, item_id: str) -> dict | None: ...           # put a kept item on top of SHOWN
    def show_latest(self, kind: str) -> list[dict]: ...        # newest of kind + its group, shown
    def shown(self) -> list[dict]: ...                         # newest first, at most 20
# item dict: {"id", "kind", "type": "image"|"text", "caption", "created", "shown_at",
#             "group", "file" (image), "w", "h" (image), "blocks" (text)}

# tablet/mermaid.py
class MermaidError(Exception): ...                            # str(e) is mmdc's error text
def render_mermaid(src: str, timeout: float = 30.0) -> bytes: ...   # PNG bytes, or raises
class Diagrams:
    def __init__(self, fix: Callable[[str, str], str | None] | None = None,
                 render: Callable[[str], bytes] = render_mermaid): ...
    def draw(self, src: str) -> bytes | None: ...             # one retry via fix(src, error)
def llm_fixer(llm) -> Callable[[str, str], str | None]: ...   # taste.llm.JsonLLM side call

# tablet/hub.py
class Tablet:
    store: ShownStore
    diagrams: Diagrams
    def set_badge(self, key: str, text: str | None, attention: bool = False) -> None: ...
    def set_appy_state(self, state: str) -> None: ...
    def show(self, what: str, text: str | None = None) -> str: ...   # show_on_tablet's JSON
    def changed(self) -> None: ...                            # bump the long-poll version

# tablet/clipboard.py
class Copyable:                                               # what "copy that" copies
    def offer(self, text: str, what: str) -> None: ...        # PR 4: the whiteboard Markdown
```

`set_badge("claude", "1 Claude waiting", attention=True)` puts a line on the APPY tile (PR 3); `None` removes it.

## Review Focus

- A note sent twice (the tablet resends after a lost response) must be saved once: the `client_id` dedupes. Test in Task 3.
- The tablet in Dummy's UI comes back to HOME later: it must show "N new" and must not jump to SHOWN. Only a change seen live jumps. Test in Task 5 (node).
- Appy's brain is down when the cached page loads: HOME must show "can't reach Appy", and the DUMMY tile must still open `http://<host>:8080/?home=…/tablet`. Test in Task 5 (node, `dummyUrl` without state).
- Mermaid that's broken twice must show as text with the note, never a blank or an exception in the tool. Test in Task 2.
- A LAN client asking for `/api/requests` or `/api/tablet/state` without a cookie must get 403 or 401. Test in Task 4 (guard).

---

### Task 1: The shown-items store and Markdown blocks

**Files:**
- Create: `tablet/__init__.py` (empty for now), `tablet/store.py`, `tablet/markdown.py`
- Test: `tests/test_tablet_store.py`

**Interfaces:**
- Produces: `ShownStore` (above); `SHOWN_MAX = 20`, `KEEP_PER_KIND = 20`, `MAX_WIDTH = 2048`, `JPEG_QUALITY = 85` in `tablet/store.py`; `md_blocks(markdown: str, draw=None) -> list[dict]` in `tablet/markdown.py`. Blocks: `{"t": "h", "level": 1-3, "runs": [...]}`, `{"t": "p", "runs"}`, `{"t": "li", "runs", "n": int|None}`, `{"t": "code", "text"}`, `{"t": "quote", "runs"}`, `{"t": "img", "png": bytes}` (the store swaps `png` for `file`), `{"t": "note", "text"}`; a run is `{"text", "b": bool, "i": bool, "code": bool}`.

- [ ] **Step 1: Failing tests:** `add_image` of a 3000×1000 PNG stores a JPEG 2048 wide (cv2.imdecode of the file: width 2048, height 683); a 800-wide image stays 800; `add_text("text", "# Hi\n\n- **a**\n- b")` gives blocks `h`, `li` (run `b=True`), `li`; a fenced ```mermaid block with `draw=lambda s: PNG` becomes an `img` block whose file exists; with `draw` returning None it becomes `code` plus `note` "couldn't draw this diagram"; 25 shown items keep 20 in `shown()` and delete the dropped files; `add_image(..., show=False)` is not in `shown()` but is `latest("look")`; `show_latest("whiteboard")` shows the newest whiteboard item and the other items of its group; the index survives a new `ShownStore` on the same root; `on_change` fires on add and show.
- [ ] **Step 2: Run** `/home/tudor/dev/appy-main/.venv/bin/python -m unittest tests.test_tablet_store -v`: fails (no module).
- [ ] **Step 3: Implement.** Index in `<root>/index.json` (written atomically: tmp + `os.replace`), files `<id>.jpg` / `<id>-<n>.png`. Pruning on each add: keep the 20 newest shown plus the 20 newest of each kind; delete the rest's files. A lock around every change (callers on several threads).
- [ ] **Step 4: Run** the tests: pass.
- [ ] **Step 5: Commit** `feat(tablet): the shown-items store and Markdown blocks`.

### Task 2: The Mermaid renderer

**Files:**
- Create: `tablet/mermaid.py`, `tablet/mermaid/package.json`, `tablet/mermaid/package-lock.json`, `tablet/mermaid/.puppeteerrc.cjs` (`skipDownload: true`), `tablet/mermaid/puppeteer.json` (`executablePath: /usr/bin/google-chrome`), `dev/check_mermaid.py`
- Modify: `.gitignore` (`tablet/mermaid/node_modules/`)
- Test: `tests/test_tablet_mermaid.py`

**Interfaces:**
- Produces: `render_mermaid`, `MermaidError`, `Diagrams`, `llm_fixer` (above). `mmdc_path() -> Path` (`APPY_MMDC` env, else `tablet/mermaid/node_modules/.bin/mmdc`). A missing `mmdc` raises `MermaidError("the Mermaid renderer isn't installed (tablet/mermaid: npm ci)")`.

- [ ] **Step 1: Failing tests:** `render_mermaid` with a fake runner (patch `tablet.mermaid._run`) that writes the output file returns its bytes; a non-zero exit raises `MermaidError` carrying stderr's last lines; `Diagrams(fix).draw` calls `fix(src, error)` once after a failure and renders its answer; a second failure returns None; `fix` returning None returns None without a second render; `llm_fixer` sends the source and the error to `complete_json` and returns `data["mermaid"]`, and None on `LLMError`.
- [ ] **Step 2: Run** `... -m unittest tests.test_tablet_mermaid -v`: fails.
- [ ] **Step 3: Implement** with `subprocess.run([mmdc, "-i", in, "-o", out, "-p", puppeteer.json, "-b", "white", "-w", "1600", "-q"], timeout=…)` in a temp dir, env `PUPPETEER_SKIP_DOWNLOAD=1`. Pin `@mermaid-js/mermaid-cli` exactly in package.json; `npm install` once to make the lockfile.
- [ ] **Step 4: Run** the tests and `dev/check_mermaid.py` (renders a good graph and reports the error for a broken one, live with Chrome).
- [ ] **Step 5: Commit** `feat(tablet): Mermaid diagrams drawn with mmdc and the system Chrome`.

### Task 3: Notes, requests and pairing

**Files:**
- Create: `tablet/notes.py`, `tablet/pairing.py`
- Test: `tests/test_tablet_notes.py`, `tests/test_tablet_pairing.py`

**Interfaces:**
- Produces, in `tablet/notes.py`:
  - `Notes(path: Path)` with `.add(text: str, client_id: str | None = None, answer_to: str | None = None) -> tuple[dict, bool]` (the note `{id, at (iso), text, answer_to}` and whether it is new), `.delete(note_id) -> bool`, `.recent(n=10) -> list[dict]` (newest first), `.last() -> dict | None`. JSONL lines: notes and `{"id", "deleted": true}` tombstones.
  - `Requests(path: Path)` with `.add(title, items, cwd=None) -> dict` (`{id, title, items, project, created, status: "open"}`), `.get(id)`, `.open() -> list[dict]`, `.answer(id, answers: dict[int, str], note_id) -> dict`, `.dismiss(id) -> bool`, `.wait(id, timeout) -> dict | None` (blocks on a Condition until it isn't open).
  - `answer_text(req: dict, answers: dict[int, str]) -> str`: ATLAS's format (`Measurements: <title> (<project>)`, `- item: value`, `(not answered: a; b)`).
  - `project_of(cwd: str | None) -> str | None`: the repo's name, following a worktree's `.git` file to its main repo.
  - Limits as ATLAS: title 80, item 120, 1–20 items, answer 200, note 20000; `ValueError` with a plain message otherwise.
- Produces, in `tablet/pairing.py`: `Pairing(devices_path: Path, now=time.monotonic)` with `.new_code() -> str`, `.redeem(code, name) -> str` (token; `PairingError` otherwise), `.device(token) -> dict | None`; `COOKIE = "appy_tablet"`, `COOKIE_MAX_AGE`, `CODE_TTL_S = 300`, `CODE_TRIES = 5`.

- [ ] **Step 1: Failing tests:** the same `client_id` twice saves one note; delete hides it from `recent` and survives a reload; `answer_text` exact strings for answered + skipped items; `project_of` for a plain repo and for a worktree (`.git` file pointing at `<repo>/.git/worktrees/x`); `Requests.wait` returns once `answer` runs on another thread, and None after its timeout; pairing: right code → token and `device(token)` finds it (after a reload too, only the hash on disk), wrong code 5 times kills it, an expired code refuses, a used code refuses.
- [ ] **Step 2: Run** both test modules: fail.
- [ ] **Step 3: Implement** (port from ATLAS `tablet.py` `Pairing`, `tablet_routes.answer_text`).
- [ ] **Step 4: Run**: pass.
- [ ] **Step 5: Commit** `feat(tablet): notes, measurement requests and pairing`.

### Task 4: The hub, its state and the LAN server

**Files:**
- Create: `tablet/hub.py`, `tablet/view.py`, `tablet/server.py`; fill `tablet/__init__.py` with `build(env=os.environ, root=DATA) -> Tablet | None`
- Test: `tests/test_tablet_server.py`, `tests/test_tablet_hub.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces:
  - `Tablet(root: Path, *, dummy_url: str = "http://127.0.0.1:8080", on_note=None, on_request=None, diagrams: Diagrams | None = None, probe=None)`; callbacks `on_note(note: dict)` and `on_request(req: dict)` run on the server's thread. Methods: `set_badge`, `set_appy_state`, `show`, `changed`, `new_pairing_code() -> str`, `version`, `wait(since: int, timeout: float) -> int`, `state(host: str, device: dict | None) -> dict`, `add_note(text, client_id=None) -> tuple[dict, bool]`, `delete_note(id) -> bool`, `answer(req_id, answers, client_id=None) -> dict`, `post_request(title, items, cwd) -> dict`, `start(host="0.0.0.0", port=8003)`, `stop()`.
  - `show(what, text)` results: `{"shown": "text", "diagrams": n, "undrawn": m}`, `{"shown": "last_look"}`; errors `{"error": "There's no screenshot to show yet: nothing was looked at."}`, `{"error": "There's no whiteboard capture to show yet."}`, `{"error": "Give the text to show."}`, `{"error": "what must be last_look, last_whiteboard or text"}`.
  - `tablet/view.py` `build_state(...) -> dict` with keys `version, clock, device, appy {state, label}, badges [{text, attention}], shown [...], notes [...], requests [...], dummy {url, ok, label}, units`. `dummy_link(arm_url, host) -> str` (ATLAS's `robot_url` with `?home=http://<host>/tablet`).
  - `tablet/server.py`: `guard(method, path, peer, host, origin, content_type, device) -> tuple[int, str] | None` (pure), `serve(tablet, host, port) -> ThreadingHTTPServer`.
- Routes: as the Global Constraints, plus `GET /tablet/appy.appcache`, `GET /api/tablet/shown/<file>`, `POST /api/tablet/notes`, `POST /api/tablet/notes/<id>/delete`, `POST /api/tablet/requests/<id>/answer`, `POST /api/tablet/requests/<id>/dismiss`, loopback `POST /api/requests` (201) and `GET /api/requests/<id>?wait=<s ≤ 60>`.

- [ ] **Step 1: Failing tests:** `guard`: a LAN peer on `/api/requests` → 403; LAN on `/api/tablet/state` without a device → 401; LAN `/tablet` → allowed; LAN host that isn't an IP literal → 403; a cross Origin → 403; a POST without JSON content type → 415; loopback `/api/tablet/state` without device → allowed. A real server on port 0 (loopback): `GET /tablet` serves the page with `charset=utf-8`; the appcache's hash changes when an asset changes; `/api/tablet/pair` sets the cookie with `Max-Age` and `Expires`; `POST /api/tablet/notes` calls `on_note` once for a resent `client_id`; `wait?since=v` returns at once when behind and after `changed()` from another thread; `POST /api/requests` returns 201 and calls `on_request`; `GET /api/requests/<id>?wait=2` returns the answer posted meanwhile. Hub: `show("last_look")` with nothing kept → the error; with a kept look → shown; `show("text", "```mermaid …")` uses `diagrams.draw`; `set_badge` shows in `state()["badges"]` and bumps the version; `dummy_link("http://127.0.0.1:8080", "192.168.0.200:8003")` == `http://192.168.0.200:8080/?home=http%3A%2F%2F192.168.0.200%3A8003%2Ftablet`.
- [ ] **Step 2: Run**: fail.
- [ ] **Step 3: Implement.** Dummy's status: a TCP connect to its host:port with a 1 s timeout, cached 15 s when up and 60 s when down (ATLAS's `ArmProbe`), injectable as `probe(url) -> bool`. `APPY_DUMMY_URL` overrides the arm URL. The feed is a version int and a `threading.Condition`.
- [ ] **Step 4: Run**: pass.
- [ ] **Step 5: Commit** `feat(tablet): the LAN server, its guard and the tablet's state`.

### Task 5: The tablet page

**Files:**
- Create: `tablet/web/index.html`, `tablet/web/tablet.css`, `tablet/web/tablet.js`, `tablet/web/kb.js` (ATLAS's, unchanged apart from the header), `tablet/web/logic.js`, `tablet/web/tablet.test.mjs`
- Test: `tests/test_tablet_page.py` (ES5 lint ported from ATLAS's `test_tablet_es5.py`, and a run of `node --test tablet/web/tablet.test.mjs`, skipped without node)

**Interfaces:**
- Consumes: the state JSON of Task 4.
- Produces, in `logic.js` (`window.AppyLogic`): ATLAS's `ConfirmTap`, `Backoff`, `Store`, `SendQueue`, plus `dummyUrl(loc: {protocol, hostname, host}, fromState: string|null) -> string`, `newCount(shown: list, seenId: string|null) -> number`, `shouldJump(prevNewestId, newestId, screen) -> bool` (true only when a newest id changed live and the screen is `home` or `appy`), `appyLine(state|null, reachable: bool, n: number) -> string` (`"can't reach Appy"`, `"idle · 2 new"`…), `Zoom` (`pinch(startDist, dist)`, `pan(dx, dy)`, `reset()`, scale clamped 1–4, pan clamped to the image's overflow).

- [ ] **Step 1: Failing node tests** for each of those (ATLAS's existing tests for the ported parts come along); the lint test over the four JS files.
- [ ] **Step 2: Run** `node --test tablet/web/tablet.test.mjs` and `... -m unittest tests.test_tablet_page`: fail.
- [ ] **Step 3: Implement** the page: screens `boot`, `pair` (keypad, "Say "pair the tablet" to Appy, then type the code"), `home` (clock, DUMMY tile, APPY tile with state, badges and "N new"; works with no state), `appy` (bar: ‹ HOME, SHOWN · NOTES, clock; SHOWN: newest item, ◂ OLDER / NEWER ▸, swipe, pinch and double-tap zoom on images, scroller for text; NOTES: request cards, note field + SEND, list with DELETE (tap twice)). Seen id kept in localStorage. `<html manifest="/tablet/appy.appcache">`.
- [ ] **Step 4: Run** both: pass. Look at it in Chrome at `http://127.0.0.1:8003/tablet` with a dev server (`dev/check_tablet.py --serve`).
- [ ] **Step 5: Commit** `feat(tablet): the tablet page (HOME, SHOWN, NOTES)`.

### Task 6: Wiring into the brain

**Files:**
- Create: `tablet/clipboard.py`, `tablet/voice.py`
- Modify: `tools.py` (`TABLET_TOOL_SCHEMAS`, `show_on_tablet`, `set_tablet`, `TOOL_MAP`), `agent.py` (`note_for_next_turn`), `ui_bridge.py` (`note`), `main.py` (build/start/stop the tablet, callbacks, `"tablet"` in `SELF_STARTED`/`TALK_ONLY`, the voice routes, status → tablet)
- Test: `tests/test_tablet_wiring.py`, `tests/test_agent.py`, `tests/test_ui_bridge.py`

**Interfaces:**
- Produces:
  - `tablet/clipboard.py`: `Klipper(bus_factory=None)` with `.copy(text) -> bool` (jeepney `org.kde.klipper` `/klipper` `org.kde.klipper.klipper.setClipboardContents`); `Copyable(clock=time.monotonic)` with `.offer(text, what)`, `.recent(window_s=900) -> tuple[str, str] | None`, `.last() -> tuple[str, str] | None`.
  - `tablet/voice.py`: `route(text: str, tablet, copyable, clipboard, notes) -> tuple[str, str] | None` → `(line, expression)`. Phrasings: "pair the tablet" / "pair my tablet" / "tablet pairing code" → `"The tablet code is 4 8 2, 9 1 3."` (and the digits are shown in the line); "copy that"/"copy it" (only with a recent copyable) and "copy my last note"/"copy the note" → `"Copied."` or `"Couldn't reach the clipboard."` / `"There's no tablet note to copy."`.
  - `note_line(note: dict) -> str`: `[Tudor typed on the tablet at 14:02: "…"]` (text cut at 600 chars).
  - `request_turn(req: dict) -> str`: the self-started prompt (one short line saying Claude, or the project, asks for N measurements on the tablet).
  - `Agent.note_for_next_turn(line: str) -> None`.
  - `UiBridge.note(note_id: str, text: str, at: str) -> None` sends `{"type": "note", "id", "text", "at"}`.
  - Tool schema `show_on_tablet(what: enum[last_look, last_whiteboard, text], text?: string)`, short description.
- [ ] **Step 1: Failing tests:** `route` for each phrasing, "copy that" with nothing recent → None, and Klipper faked; `note_line` format and cut; `request_turn` names the project and count; `Agent.note_for_next_turn` puts the line in the next user message and keeps it in history; `UiBridge.note` payload; `tools.show_on_tablet` without a tablet → `{"error": "The tablet isn't set up."}`, with a fake → passes through; `forced_call` doesn't swallow "pair the tablet" (the route runs before it, in main).
- [ ] **Step 2: Run**: fail.
- [ ] **Step 3: Implement**, and in `main.py`: `tablet = tablet_pkg.build()`; `on_note` → `ui.note`, `agent.note_for_next_turn(note_line(note))`, `copyable.offer(text, "note")`; `on_request` → queue `"tablet"` only if `presence.is_present()` and `tools.current_mode() != "focus"`; answers become notes (through `on_note`); status emits also `tablet.set_appy_state`; the voice route runs right after the quit check, says its line like the bye (speak, `agent.record_said`), and skips the model; `tablet.stop()` in `finally`.
- [ ] **Step 4: Run** the full suite: pass.
- [ ] **Step 5: Commit** `feat(tablet): show_on_tablet, tablet notes in the chat, pairing and copy by voice`.

### Task 7: The "from the tablet" bubble in appy-ui

**Files:**
- Modify: `appy-ui/src/protocol.rs` (`BackendEvent::Note { id, text, at }` + test), `appy-ui/src/events.rs`, `appy-ui/src/chat.rs` (`push_tablet_note(text, at)`), `appy-ui/src/style.css`, `tests/test_protocol.py`
- [ ] **Step 1: Failing tests:** Rust: `{"type":"note","id":"n-1","text":"hi\nthere","at":"14:02"}` parses to `Note`; Python: `UiBridge.note`'s payload keys equal the Rust variant's fields (`rust_variant_fields("Note")`).
- [ ] **Step 2: Run** `cargo test` and the protocol test: fail.
- [ ] **Step 3: Implement:** a bubble on the left with a small header "from the tablet · 14:02", the text, and a `GestureClick` that sets `widget.clipboard()` text and flips the header to "copied" for 2 s.
- [ ] **Step 4: Run**: pass; `cargo build` clean.
- [ ] **Step 5: Commit** `feat(ui): tablet notes as a bubble that copies on click`.

### Task 8: `bin/appy-request`

**Files:**
- Create: `bin/appy-request` (Python, stdlib only, executable)
- Test: `tests/test_appy_request.py`
- [ ] **Step 1: Failing tests** (load it with `importlib.machinery.SourceFileLoader`, a real tablet server on port 0): sends title/items/cwd and prints "Sent to the workbench tablet"; exit 1 with "Appy isn't running" when nothing listens; exit 2 on usage; `--wait` prints the answer text once answered, and exits 3 with "No answer within 9 minutes" when its (patched) budget runs out; `--port` override.
- [ ] **Step 2: Run**: fail.
- [ ] **Step 3: Implement** (ATLAS's `request_client.py` plus `--wait`: long-polls `GET /api/requests/<id>?wait=50` until answered or 540 s).
- [ ] **Step 4: Run**: pass.
- [ ] **Step 5: Commit** `feat(tablet): appy-request for Claude Code agents`.

### Task 9: Docs and live checks

**Files:**
- Modify: `README.md` (a "Tablet" section: what it does, `APPY_TABLET`, `APPY_TABLET_HOST`, `APPY_DUMMY_URL`, `APPY_MMDC`, the mermaid install, pairing, and Tudor's steps: retire ATLAS's `tablet_lan`, the tablet's start page, the `atlas-request` wrapper content), `PROTOCOL.md` (`note`, the tablet HTTP API), `CLAUDE.md` (one line for `tablet/`)
- Create: `docs/whats-new-4.5.md` (PR 1 heading), `dev/check_tablet.py` (serves the real page on loopback with sample items, for a browser check; `--lan` to try the tablet)
- [ ] **Step 1:** Write them; run both full suites.
- [ ] **Step 2: Commit** `docs(tablet): README, protocol and what's new for the tablet`.

## As built (notes for review)

- `tablet/voice.py` holds the code routes and lines; `main.py` runs them right after the quit
  check through `say_ready` (like the bye). The pairing code is also in the chat (the said line)
  and printed in the terminal.
- `Copyable` and `Klipper` live in `main.py`'s scope (`copyable.offer(text, what)` is where PR 4
  wires the whiteboard Markdown).
- The request turn's prompt (`voice.request_turn`) carries only the item count and the project
  name, never the agent's title or items (they come from an agent, not Tudor). It's logged as
  `presence`, so memory leaves it out, like the remark and printer turns.
- `appy-request --wait` exits 0 with the answers, 3 after 9 minutes, 4 when Tudor skips it, 1
  when Appy is gone, 2 on bad input.
- The page opens on SHOWN or NOTES with `#shown` / `#notes` (for previews on the laptop);
  `dev/check_tablet.py --shot DIR` takes headless screenshots of all three.
- Not verified on the real tablet (Tudor's away and the tablet isn't to be touched): Android 4.2
  WebKit, AppCache offline start, pinch-zoom memory with 2048 px images. Klipper isn't called by
  any test or check that ran (`dev/check_clipboard.py` is there for Tudor).

### Review fixes

- `server.py`: `Content-Length` must be plain digits (a negative one read until the peer hung
  up); the handler has a 30 s socket `timeout`. The long-polls wait on a Condition, not the
  socket, so they're unaffected (tested with a 0.5 s timeout).
- `say_ready` ("pair the tablet", "copy that") begins a status turn
  (`queued=source == "text"`) and sets the phase back to idle in its `finally`, like `run_turn`.
- `compaction.render`: on a self-started turn only the prompt (last paragraph) becomes the
  marker; a tablet note or memory line in front of it is kept. `SELF_STARTED_TAGS` adds
  `"[tablet] "` (the request turn keeps its tag; memory already drops it by log source).
- `mermaid.py`: `MermaidUnavailable` (not installed, OSError, timeout) skips the model fix; one
  `show()` gets 45 s for all its diagrams (`Diagrams.drawer`; a fix only with 20 s left); on a
  timeout mmdc gets SIGTERM, then SIGKILL after 5 s (checked live: no Chrome left behind).
  `draw_src` has the shape `feat/vision-whiteboard` gives it, so that merge can take this side.
- `appy-request --wait-for <id>` waits again without posting; USAGE and the README say to run
  it with a 600000 ms Bash timeout.
- The page keys "something new" on `id + shown_seq` (`logic.js` `shownKey`); `when` changes
  format at midnight.
- A bare "copy that" counts within 2 min of the copyable arriving; "copy it to the clipboard"
  and "copy the whiteboard" keep 15 min.
- Known flaky, also on main: `test_agent` `test_preheat_racing_a_turn_keeps_the_turns_ratio`
  (a 0.3 s thread join) fails about one full run in three under load; passes alone.
