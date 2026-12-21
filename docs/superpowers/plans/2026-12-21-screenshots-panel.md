# Screenshots panel (appy-ui): the card, click to copy, drag out, Smartboard/Tablet targets

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The overlay shows Appy's screenshots list as a card: a click selects a thumbnail and copies its image, a drag takes it into another app, and while dragging two targets (Smartboard, Tablet) send it there; voice and its ✕ open and close it.

**Architecture:** A new card kind (`CardKind::Screenshots`) beside the desk and usage cards, drawn by a new module `appy-ui/src/shots.rs` (`ShotsCardUi`): a header (title, count, a toast line, ✕), a scrolled grid of thumbnails, and a targets bar overlaid on the card's bottom that shows only during a drag. It speaks the messages PR 1 added (`screenshots`, `screenshots_close`, `screenshot_sent`; back: `screenshot_select`, `screenshot_send`, `screenshots_closed`). Images are local files (the overlay runs on the same machine as the brain): thumbs are loaded as `gdk::Texture`s in small batches, the full image only on a click (clipboard) or a drag.

**Tech Stack:** Rust 2024, gtk4 0.9 (`v4_8`), gtk4-layer-shell; `cargo test`; the Python suite for the drift test.

**Spec:** `docs/superpowers/specs/2026-12-21-screenshots-design.md`. **Builds on:** `docs/superpowers/plans/2026-12-21-screenshots-appy.md` (PR 1, `feat/screenshots`): branch `feat/screenshots-panel` from `feat/screenshots`.

## Global Constraints

- appy is a PUBLIC repo: no IPs, host names, user names or personal paths anywhere (code, tests, the mock, docs, PR).
- Tests never reach a real clipboard, screen, tablet or board. Visual checks run the overlay under GTK's Broadway backend against `dev/mock_backend.py --shots`, never on the desktop session: `APPY_WS_URL` and `APPY_PILL_ADDR` always point at your own ports, never 8001–8004 (the real Appy and overlay run on this machine).
- One click both selects and copies; dragging out works like copy-paste; the targets appear only while dragging; text from the backend goes into labels as text (`Label::set_text`), never markup.
- Panel labels come from the backend (`label`): "Screenshot", "Appy", "Whiteboard", "Smartboard".
- Commands: `cd appy-ui && cargo test`; `.venv/bin/python -m unittest discover -s tests -t .` (the main checkout's venv from a worktree without one).
- PR: `VERSION` jv4.6.3 → jv4.6.4, WHATS_NEW entry at the top, PROTOCOL.md (only if a field changes) and CLAUDE.md updated.
- Commits: author AND committer Tudor, from the repo's merge history, NO `Co-authored-by` line:
  `AN=$(git log -1 --merges --format=%an origin/main); AE=$(git log -1 --merges --format=%ae origin/main)`, then
  `GIT_AUTHOR_NAME="$AN" GIT_AUTHOR_EMAIL="$AE" GIT_COMMITTER_NAME="$AN" GIT_COMMITTER_EMAIL="$AE" git commit -m "..."`.

## The messages (from PR 1; this PR only consumes them)

Backend → UI: `{"type": "screenshots", "items": [{"id", "source": "mine"|"look"|"whiteboard"|"smartboard", "label", "title", "at", "path", "thumb"}], "selected": id|null}` (open or refresh in place; `thumb` may be `""`), `{"type": "screenshots_close"}`, `{"type": "screenshot_sent", "id", "to": "smartboard"|"tablet", "error": str|null}`.
UI → backend: `{"type": "screenshot_select", "id"}`, `{"type": "screenshot_send", "id", "to"}`, `{"type": "screenshots_closed"}`.

## Constants (`appy-ui/src/shots.rs`)

`SHOTS_WIDTH = 372`, `COLUMNS = 3`, `THUMB_W = 112`, `THUMB_H = 72`, `BODY_MAX = 420` (the grid scrolls past it), `THUMBS_PER_TICK = 12` (textures loaded per idle callback), `TOAST = 2.5 s`, `COPIED = 1.5 s`, `SEND_WAIT = 5 s` (no `screenshot_sent` by then: "Appy didn't answer").

## Review Focus

1. A thumb that's `""` or a file deleted since the list came (Tudor cleaned his folder): a placeholder tile, a click says "Couldn't copy", a drag offers nothing (no drag starts); nothing panics. Test: Task 3 `thumb_queue_skips_failed_and_empty`, Task 4 `drag_content_needs_a_file`; Broadway check "missing file".
2. A refresh arriving while a thumbnail is held mid-drag, or right after a click: the drag and the selection survive (the grid is rebuilt only when the ids changed, and never during a drag: the newest list is applied at drag end). Test: Task 3 `update_plan_in_place_or_rebuild`; Broadway check "refresh mid-drag".
3. 120 items arriving at once: the card shows at once with placeholders and the textures fill in over a few frames (≤ 12 per idle callback). Test: Task 3 `thumb_queue_takes_at_most_a_batch`; Broadway check with 120 items.
4. ✕, then "open my screenshots" again while the card is still flying back: it comes back (a leaving card takes new content). Test: Task 2 `a_closed_shots_card_comes_back_on_new_content`.
5. A drop while Appy is down: the toast says "Appy didn't answer" after 5 s instead of nothing. Test: Task 4 `send_wait_expires`.

---

### Task 1: The protocol

**Files:**
- Modify: `appy-ui/src/protocol.rs`
- Test: `appy-ui/src/protocol.rs` (its `tests` module), `tests/test_protocol.py`

**Interfaces:**
- Produces:
  - `BackendEvent::Screenshots { items: Vec<ScreenshotItem>, #[serde(default)] selected: Option<String> }`, `BackendEvent::ScreenshotsClose`, `BackendEvent::ScreenshotSent { id: String, to: SendTarget, #[serde(default)] error: Option<String> }`.
  - `pub struct ScreenshotItem { pub id: String, pub source: ShotSource, pub label: String, pub title: String, pub at: i64, pub path: String, #[serde(default)] pub thumb: String }` (Debug, Clone, PartialEq, Deserialize).
  - `pub enum ShotSource { Mine, Look, Whiteboard, Smartboard, #[serde(other)] Other }` (snake_case).
  - `pub enum SendTarget { Smartboard, Tablet }` (Serialize + Deserialize, snake_case, Copy).
  - `ClientEvent::ScreenshotSelect { id: String }`, `ClientEvent::ScreenshotSend { id: String, to: SendTarget }`, `ClientEvent::ScreenshotsClosed`.

- [ ] **Step 1: Write the failing tests:**
  - Rust `screenshots_messages_parse`: the JSON of a `screenshots` with two items (one `"thumb": ""`, one without `thumb`, one with `"source": "phone"` → `ShotSource::Other`) and `"selected": null` parses; `{"type":"screenshots_close"}` parses; `{"type":"screenshot_sent","id":"m-1","to":"tablet","error":null}` parses with `to == SendTarget::Tablet`.
  - Rust `screenshot_client_events_serialize`: `serde_json::to_value(ClientEvent::ScreenshotSend { id: "m-1".into(), to: SendTarget::Smartboard })` equals `{"type":"screenshot_send","id":"m-1","to":"smartboard"}`; `ScreenshotsClosed` → `{"type":"screenshots_closed"}`; `ScreenshotSelect` → `{"type":"screenshot_select","id":"m-1"}`.
  - Python drift (`tests/test_protocol.py`): `test_screenshot_item_matches_rust` (`rust_struct_fields("ScreenshotItem") == set(screenshots.library.ITEM_FIELDS)`), `test_screenshot_sources_and_targets` (`set(LABELS) <= set(rust_enum("ShotSource").values())`, `set(rust_enum("SendTarget").values()) == set(ui_bridge.SEND_TO)`).
- [ ] **Step 2: Run** `cd appy-ui && cargo test protocol` and `.venv/bin/python -m unittest tests.test_protocol -v` → FAIL.
- [ ] **Step 3: Implement** the types (doc comments in the file's style). `events.rs` gets temporary no-op arms so it compiles.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `appy-ui: the screenshots messages`.

### Task 2: A fifth card: placed, opened, closed

**Files:**
- Create: `appy-ui/src/shots.rs` (the card's shell and header for now: title "Screenshots", a count label, a toast label, a ✕ `Button`; `hovered: Rc<Cell<bool>>` like the desk card's)
- Modify: `appy-ui/src/main.rs` (`mod shots;`), `card.rs` (`CardKind::Screenshots`, `ALL` of 5, index 4, `times_out()` false for Desk and Screenshots), `state.rs` (`cards: [Option<Card>; 5]`), `ui.rs` (`pub shots: ShotsCardUi`, `stage.add_overlay`, `card_pos` of 5, the child-position branch using `natural_height_size` like desk/usage, `card_shell`, `card_size`), `tick.rs` (`card_slot` and `step_card`), `events.rs` (the three arms), `app.rs` (`set_on_send`, `set_on_close`), `style.css` (`.shots-card`, header, toast)
- Test: `appy-ui/src/state.rs` tests, `appy-ui/src/layout.rs` tests

**Interfaces:**
- Consumes: Task 1's events; `layout::desk_slot`, `layout::desk_target`, `Card::refresh/dismiss`.
- Produces: `ShotsCardUi::new() -> Self`, `set_on_send(&self, f: impl Fn(ClientEvent) + 'static)`, `set_on_close(&self, f: impl Fn() + 'static)` (the ✕; the App dismisses the card and sends `ClientEvent::ScreenshotsClosed`), `set(&self, items: &[ScreenshotItem], selected: Option<&str>)` (header count only in this task), `sent(&self, to: SendTarget, error: Option<&str>)` (toast, Task 4 fills it), `is_dragging(&self) -> bool` (false until Task 4).
- Placement: `card_slot(Screenshots)` = `layout::desk_slot(body, clear_of, keep_clear, size, window, side, memory)` with `keep_clear` = the weather/music column (when up) + the desk card's rect + the usage card's rect + the open chat (not in glass mode). The usage card's `keep_clear` gains the screenshots card's rect. `step_card` for Screenshots eases with `layout::desk_target(slot, pos, size, window, hovered || is_dragging())`, like the desk card.
- Events: `Screenshots` → `self.ui.shots.set(&items, selected.as_deref())` then `show_card(.., CardKind::Screenshots, ..)`; `ScreenshotsClose` → that card's `dismiss(now)`; `ScreenshotSent` → `self.ui.shots.sent(to, error.as_deref())`.

- [ ] **Step 1: Write the failing tests:**
  - `state.rs` `the_shots_card_stays_until_closed`: `CardKind::Screenshots.times_out()` and `CardKind::Desk.times_out()` are false while the other three are true (tick.rs calls `Card::expire` only for kinds that time out), `CardKind::ALL.len() == 5` with `index()` 0..=4 each once, and a `Card` leaves after `dismiss`.
  - `state.rs` `a_closed_shots_card_comes_back_on_new_content`: dismissed, then `refresh(now)` → `leaving_since.is_none()`.
  - `layout.rs` `shots_slot_keeps_clear_of_desk_and_usage`: `desk_slot` with `keep_clear` holding a desk rect and a usage rect beside the body → the returned rect overlaps neither (use the existing test helpers' window and body sizes).
- [ ] **Step 2: Run** `cargo test` → FAIL (no `CardKind::Screenshots`).
- [ ] **Step 3: Implement.** The header row: title left, count (`"120"`), toast (hidden when empty), ✕ (`Button::with_label("✕")`, `.shots-close`, pointer cursor, tooltip "Close"). The card root gets `.shots-card` and `SHOTS_WIDTH`.
- [ ] **Step 4: Run** `cargo test` → PASS; `cargo build` clean of new warnings.
- [ ] **Step 5: Commit** `appy-ui: the screenshots card opens, sits clear of the others, closes`.

### Task 3: The grid: thumbnails, selection, click = select + copy

**Files:**
- Modify: `appy-ui/src/shots.rs`, `style.css`
- Test: `appy-ui/src/shots.rs` (`tests` module)

**Interfaces:**
- Consumes: Task 2's `ShotsCardUi`.
- Produces (pure, tested):
  - `when_text(at: i64, now: i64) -> String`: local time; today `"14:02"`, within the last 6 days `"Mon 14:02"`, older `"21 Dec"`, a future or zero `at` `""`.
  - `enum UpdatePlan { InPlace, Rebuild }` and `update_plan(shown: &[String], new: &[String], dragging: bool) -> Option<UpdatePlan>`: `None` while dragging (keep the newest list and apply it at drag end), `InPlace` when the ids are the same in the same order (selection and thumbs updated on the existing tiles), else `Rebuild`.
  - `struct ThumbQueue` with `fn new(paths: impl IntoIterator<Item = String>) -> Self`, `fn take(&mut self, loaded: &HashSet<String>, failed: &HashSet<String>) -> Vec<String>`: at most `THUMBS_PER_TICK` paths, skipping `""`, loaded and failed ones, in list order.
- Behaviour: each tile is a `GtkBox` (`.shot`) with a `gtk::Picture` (`THUMB_W`×`THUMB_H`, `ContentFit::Cover`, a neutral placeholder until its texture loads) and a line `"{label} · {when}"` (`.shot-meta`), tooltip = `title`; a `gtk::FlowBox` (`COLUMNS` per line, no selection mode: selection is the `.selected` class) inside a `ScrolledWindow` (`max_content_height(BODY_MAX)`, `propagate_natural_height`). Empty list: one label "No screenshots yet". Textures: a cache `HashMap<String, gdk::Texture>` keyed by thumb path, filled by a `glib::idle_add_local` loop over `ThumbQueue` (`gdk::Texture::from_filename`; a failure goes into `failed`), entries not in the newest list dropped.
- Click (a `GestureClick` released on a tile, not after a drag): mark it `.selected` (only one), send `ClientEvent::ScreenshotSelect { id }`, copy: load the full `path` as a texture off the main thread (`gio::spawn_blocking(move || gdk::Texture::from_filename(&path))`; if `gdk::Texture` isn't `Send` in this gtk-rs, read the bytes there and make the texture with `gdk::Texture::from_bytes` on the main thread), then `tile.clipboard().set_texture(&texture)`; toast "Copied" for `COPIED`, or "Couldn't copy" (file gone or unreadable). The selection from the backend's `selected` is applied on every `set`.

- [ ] **Step 1: Write the failing tests:** `when_text_cases` (fixed `now`: same day, 3 days back → weekday form, 40 days back → `"21 Dec"`-style, `at == 0` → `""`); `update_plan_in_place_or_rebuild` (same ids → `InPlace`; one new id on top → `Rebuild`; dragging → `None`); `thumb_queue_takes_at_most_a_batch` (30 paths → 12, then the next 12 when the first 12 are in `loaded`); `thumb_queue_skips_failed_and_empty`.
- [ ] **Step 2: Run** `cargo test shots` → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `appy-ui: the screenshots grid; a click selects and copies`.

### Task 4: Drag out, and the Smartboard/Tablet targets

**Files:**
- Modify: `appy-ui/src/shots.rs`, `style.css`
- Test: `appy-ui/src/shots.rs`

**Interfaces:**
- Consumes: Task 3's tiles; `SendTarget`.
- Produces (pure, tested): `drag_mime(path: &str) -> Option<&'static str>` (`.png` → `"image/png"`, `.jpg`/`.jpeg` → `"image/jpeg"`, `.webp` → `"image/webp"`, case-insensitive, else None); `sent_text(to: SendTarget, error: Option<&str>) -> String` (`"On the smartboard"`, `"On the tablet"`, or the error); `send_wait_expired(sent_at: Instant, answered: bool, now: Instant) -> bool` (true past `SEND_WAIT` without an answer).
- Behaviour:
  - Each tile has a `gtk::DragSource` (action COPY). `prepare`: None when the file is missing (no drag); else `gdk::ContentProvider::new_union` of a `gdk::FileList` holding `gio::File::for_path(path)` (as a value) and, when `drag_mime` knows the type, `ContentProvider::for_bytes(mime, &glib::Bytes::from_owned(file bytes))`. `drag_begin`: the thumb's texture as the drag icon (`set_icon`, hotspot at its middle), remember the dragging id, add `.dragging` to the card root and show the targets bar. `drag_end`: hide the bar, forget the id, apply a list that arrived meanwhile (`update_plan`).
  - The card's body becomes a `gtk::Overlay`: the scrolled grid is its child, the targets bar an overlay child at the bottom (`valign End`, hidden unless dragging): two tiles side by side, "Smartboard" and "Tablet" (`.shots-target`), each with a `gtk::DropTarget` for `gdk::FileList` (COPY). `enter` → `.over` and COPY, `leave` → remove `.over`, `drop` → `ClientEvent::ScreenshotSend { id: dragging id, to }`, toast "Sending…", remember `(sent_at, to)`; return true. The bar fades with opacity in CSS (no layout animation).
  - `sent()` shows `sent_text` for `TOAST`; a `glib::timeout_add_local_once(SEND_WAIT)` shows "Appy didn't answer" when `send_wait_expired`.
- [ ] **Step 1: Write the failing tests:** `drag_mime_cases`; `drag_content_needs_a_file` (factor the "is there anything to drag" check as `drag_payload(path: &str) -> Option<(String, Option<&'static str>)>`: a temp file → `Some((path, Some("image/png")))`, a missing path → None, a `.bmp` file → `Some((path, None))`); `sent_text_cases`; `send_wait_expires` (answered → false at any time; unanswered → false at 4.9 s, true at 5.1 s).
- [ ] **Step 2: Run** `cargo test shots` → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `appy-ui: drag a screenshot out, or onto the Smartboard or Tablet target`.

### Task 5: The mock, a Broadway check, docs, version

**Files:**
- Modify: `dev/mock_backend.py` (`--shots`), `CLAUDE.md` (`shots.rs` in the overlay's description, the Broadway check), `WHATS_NEW.md`, `VERSION`, `PROTOCOL.md` (only if anything differs from PR 1's text)

**Interfaces:**
- `dev/mock_backend.py --shots`: makes a temp dir (`tempfile.mkdtemp()`) with 7 sample PNGs (OpenCV, coloured shapes, one 4000×1200) and their thumbs, plus one item whose file is then deleted (Review Focus 1); on connect sends `screenshots` (newest first, one per source); typed "open"/"close" send `screenshots`/`screenshots_close`; `MOCK_SHOTS=120` sends 120 items (thumbs made from the 7, cycled); 6 s after connect it sends the list again with one new item on top (a refresh mid-drag); prints every `screenshot_*` it gets and answers `screenshot_send` with `screenshot_sent` (`MOCK_SHOTS_FAIL=1`: `error: "The tablet isn't set up."`; `MOCK_SHOTS_SILENT=1`: no answer). Docstring updated.

- [ ] **Step 1: Broadway check.** In one shell each (ports your own, never 8001–8004):
  - `gtk4-broadwayd :9 &` (serves `http://127.0.0.1:8089/`)
  - `MOCK_PORT=8711 .venv/bin/python dev/mock_backend.py --shots &`
  - `cd appy-ui && GDK_BACKEND=broadway BROADWAY_DISPLAY=:9 APPY_WS_URL=ws://127.0.0.1:8711/ws APPY_PILL_ADDR=127.0.0.1:8712 cargo run`
  - Open `http://127.0.0.1:8089/` (Playwright if this machine has it, else a browser) and check, screenshotting each: the card beside Appy with 3 columns, labels and times; a click → the tile ringed, the mock prints `screenshot_select`, the toast says "Copied" (Broadway's clipboard is the page's, not the desktop's); a drag → the targets bar appears, a drop on "Tablet" → the mock prints `screenshot_send … tablet`, the toast "On the tablet"; with `MOCK_SHOTS_FAIL=1` the error text; with `MOCK_SHOTS_SILENT=1` "Appy didn't answer"; hold a drag across the 6 s refresh → the drag completes and the new item appears after; the missing-file tile → placeholder, a click → "Couldn't copy", no drag; `MOCK_SHOTS=120` → the card shows at once and thumbs fill in; ✕ then typing "open" → it comes back. Stop everything you started (by PID).
- [ ] **Step 2: Docs and version.** CLAUDE.md (overlay files: `shots.rs` the screenshots card; the Broadway check command). WHATS_NEW `## jv4.6.4` at the top: his screenshots panel is on the overlay now; a click copies one, a drag takes it anywhere or onto Smartboard/Tablet. VERSION `jv4.6.4`.
- [ ] **Step 3: Run** `cd appy-ui && cargo test` and the whole Python suite → PASS (paste both summary lines into the PR).
- [ ] **Step 4: Commit** `appy-ui: screenshots panel docs; jv4.6.4`. Push `feat/screenshots-panel`, open the PR with base `feat/screenshots` (retarget to `main` once PR 1 merges, before deleting its branch): what, how it was checked (the Broadway screenshots), and "for Tudor to try on the desktop" (paste into Claude in the browser after a click; drag into Claude and into Dolphin; drop onto Smartboard with the board up; KWin may treat a drag out of a layer-shell surface differently than Broadway does). Body ends with "🤖 Generated with [Claude Code](https://claude.com/claude-code)". Don't merge.
