# Screenshots (appy): the library, voice, sending to the smartboard and the tablet, boards back

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Appy keeps one list of every screenshot (Tudor's folder, his own looks and whiteboard photos, smartboard pages sent back), sends any of them to the Lab Hub's smartboard or the tablet on Tudor's word, opens and closes the overlay's screenshots panel by voice, and takes pages back from the board.

**Architecture:** A new package `screenshots/`: `library.py` (sources, ids, thumbnails, board copies, the sent log), `smartboard.py` (pushes the board acknowledges), `send.py` (one `send(id, to)` for voice, click+voice and drag), `panel.py` (the overlay card's state), `voice.py` (open/close routes), `__init__.py` (`build`, `attach_hub`). The board hears of a push through the UiFeed it already long-polls (a board-only `smartboard_push`, replayed on every reset until acked) and fetches the image from new tablet-server routes; it sends pages back as `image/png` to one more route. `send_screenshot` is a new tool, forced for clear phrasings.

**Tech Stack:** Python 3 (stdlib, OpenCV/numpy already used by `tablet/store.py`), `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-21-screenshots-design.md`

**Branch:** `feat/screenshots` (this worktree; the spec is its first commit). This is PR 1 of 3: the overlay panel (`2026-12-21-screenshots-panel.md`) builds on it, and lab-hub's smartboard PR uses its routes.

## Global Constraints

- appy is a PUBLIC repo: no IPs, host names, user names or personal paths in code, tests, docs, commit messages or the PR. Defaults only as `Path.home() / "..."`; tests use `tempfile` dirs.
- Tests never reach a real clipboard, screen (Spectacle), tablet, board, D-Bus or host: fakes and temp dirs only; the server tests bind `127.0.0.1:0`.
- Never use ports 8001–8004 for anything you start (the real Appy runs on this machine).
- Tudor's screenshot folder is read only: never write, move or delete there.
- Nothing leaves the workstation without Tudor asking (his words naming the smartboard/tablet, a selection + his words, or a drag onto a target): Appy's own looks are never pushed on their own; the board's strip lists only what was sent to the board or the tablet.
- Returned pages are kept forever in `~/Pictures/Smartboard/` (`APPY_SMARTBOARD_DIR`), never pruned.
- "Smartboard" is the Lab Hub board on the TV; "whiteboard" stays the camera capture (`whiteboard_call`, `show_on_tablet("last_whiteboard")`, `whiteboard/`): untouched.
- Panel labels: Tudor's own "Screenshot", Appy's looks "Appy", camera photos "Whiteboard", returned pages "Smartboard".
- `APPY_SCREENSHOTS=0` turns the whole feature off.
- Run the suite with the appy venv: `.venv/bin/python -m unittest discover -s tests -t .` (from a worktree without a venv, the main checkout's `../appy/.venv/bin/python`).
- PR: bump `VERSION` jv4.6.2 → jv4.6.3 (after appy #111, which is jv4.6.2), WHATS_NEW entry at the top, PROTOCOL.md and CLAUDE.md updated.
- Commits: author AND committer Tudor, from the repo's merge history, with NO `Co-authored-by` line:
  `AN=$(git log -1 --merges --format=%an origin/main); AE=$(git log -1 --merges --format=%ae origin/main)`, then
  `GIT_AUTHOR_NAME="$AN" GIT_AUTHOR_EMAIL="$AE" GIT_COMMITTER_NAME="$AN" GIT_COMMITTER_EMAIL="$AE" git commit -m "..."`.

## Constants (decided here; the spec left them to the builder)

| Name | Where | Value |
|---|---|---|
| `MINE_DIR` | `screenshots/library.py` | `Path.home() / "Pictures/Screenshots"`, env `APPY_SCREENSHOTS_DIR` |
| `BOARD_DIR` | same | `Path.home() / "Pictures/Smartboard"`, env `APPY_SMARTBOARD_DIR` |
| `CACHE` | same | `Path.home() / ".local/share/appy/screenshots"` (`thumbs/`, `board/`, `sent.json`, `pending.json`) |
| `EXTS` | same | `(".png", ".jpg", ".jpeg", ".webp")` (case-insensitive) |
| `PANEL_MAX` | same | 120 items in the panel |
| `THUMB_SIDE` | same | 256 px longest side, JPEG q80 |
| `BOARD_SIDE` | same | 2048 px longest side, JPEG q90 (what the board gets) |
| `STRIP_MAX` / `SENT_KEEP` | same | 8 / 50 |
| `PENDING_MAX` / `PENDING_MAX_S` | `screenshots/smartboard.py` | 10 / 24 h |
| `PAGE_MAX` / `PAGE_SIDE_MAX` | `screenshots/library.py` | 20 MiB / 16384 px |
| `PANEL_POLL_S` | `screenshots/panel.py` | 2.0 s while the panel is open |

## Interfaces with the other two PRs (the contract)

**Overlay (WebSocket :8001, PR 2 draws it).** Backend → UI:
- `{"type": "screenshots", "items": [Item], "selected": id | null}`: open the panel or refresh it in place. Replayed to a UI that connects while it's open.
- `{"type": "screenshots_close"}`: hide it. Replayed on connect while it's closed.
- `{"type": "screenshot_sent", "id", "to": "smartboard" | "tablet", "error": str | null}`: a drop onto a target landed (or why not).
- `Item = {"id", "source": "mine" | "look" | "whiteboard" | "smartboard", "label", "title", "at": epoch s, "path": absolute file, "thumb": absolute JPEG or ""}` (`""` = not made yet; a later `screenshots` carries it). `ITEM_FIELDS` in `screenshots/library.py` is that tuple.

UI → backend: `{"type": "screenshot_select", "id"}` (a click: selected, the overlay copies the image itself), `{"type": "screenshot_send", "id", "to"}` (a drop onto a target), `{"type": "screenshots_closed"}` (its ✕). The Lab Hub can't send these (`lab_hub.UI_ACTIONS` unchanged), and `UiFeed` never passes the three backend messages to the board (`OVERLAY_ONLY`).

**Board (tablet server :8003 behind the pairing, PR 3 uses it through hub-server):**
- UiFeed message, board only: `{"type": "smartboard_push", "id": "p-<8 hex>", "item": <library id>, "title", "at"}`; every pending push is repeated in each `reset` until acked.
- `GET /api/tablet/hub/pictures/<id>`: the item as JPEG (≤ 2048 px); `GET /api/tablet/hub/pictures/<id>/thumb`: JPEG ≤ 256 px. 404 unless the id is pending or in the strip.
- `POST /api/tablet/hub/smartboard/ack` `{"ids": ["p-…"]}` → 200 `{"ok": true, "acked": n}`.
- `POST /api/tablet/hub/smartboard/page`, body the PNG, `Content-Type: image/png`, ≤ 20 MiB → 201 `{"ok": true, "id": "b-…"}`; 400 not a PNG (or a side over 16384), 413 too big, 415 another type, 404 off.
- Snapshot card `pictures`: `{"items": [{"id", "title", "label", "at"}]}`, newest first, ≤ 8: what was sent to the smartboard or the tablet.

## Review Focus

1. Tudor's folder holds something odd (a non-image named `.png`, a file Spectacle is still writing, a 7000 px PNG, the folder missing): the list still comes out, that item has no thumb (`""`) and is retried next scan; nothing raises. Test: Task 1 `test_odd_files_never_break_the_list`, `test_no_folder_is_an_empty_list`.
2. Hundreds of screenshots: `items()` never waits on thumbnailing (a fake slow thumbnailer), at most 120 items, thumbs arrive later through `on_change`. Test: Task 1 `test_listing_never_waits_for_thumbnails`.
3. The board off for hours, or reloading before it acks: each reset repeats the pending pushes, an ack removes them, an Appy restart keeps them (file), older than 24 h or past 10 they're dropped; the store pruning the look meanwhile still serves it (board copy cached). Test: Task 3 `test_pending_survives_restart_and_expires`, `test_a_pruned_look_is_still_served`.
4. A board upload that isn't a PNG, is over 20 MiB, or claims 50000×50000 in its header: 400/413 and nothing saved. Test: Task 4 `test_page_upload_refusals`.
5. A selection left from a panel that has since closed: "send it to the smartboard" means the screen (or the last look), never the old selection. Test: Task 5 `test_closing_forgets_the_selection`, Task 6 `test_after_closing_send_means_the_screen`.

---

### Task 1: The library: Tudor's folder, Appy's images, returned pages, thumbnails

**Files:**
- Create: `screenshots/__init__.py` (docstring + `build` stub returning None for now), `screenshots/library.py`, `screenshots/thumbs.py`
- Modify: `tablet/store.py` (`add_image(..., origin: str | None = None)` stores `"origin"` on the item when given)
- Test: `tests/test_screenshots_library.py`, `tests/test_tablet_store.py` (origin kept)

**Interfaces:**
- Produces in `screenshots/thumbs.py`: `fitted_jpeg(src: Path, max_side: int, quality: int) -> tuple[bytes, int, int]` (ValueError if not an image; uses `cv2.imdecode` on the file bytes, `INTER_AREA`, never upscales); `cache_name(path: Path) -> str` (`sha1(f"{path}|{size}|{mtime_ns}")[:16]`, so a rewritten file gets a new thumb).
- Produces in `screenshots/library.py`:
  - `ITEM_FIELDS = ("id", "source", "label", "title", "at", "path", "thumb")`, `LABELS = {"mine": "Screenshot", "look": "Appy", "whiteboard": "Whiteboard", "smartboard": "Smartboard"}`.
  - `class Library(mine_dir: Path, board_dir: Path, cache: Path, store=None, on_change: Callable[[], None] | None = None, thumbnail: Callable[[Path, Path], None] | None = None)`; `thumbnail(src, dest)` defaults to writing `fitted_jpeg(src, THUMB_SIDE, 80)` to `dest` (tests pass a fake).
  - `items(limit: int = PANEL_MAX) -> list[dict]`: newest first by `at`; each dict has exactly `ITEM_FIELDS`; missing thumbs are `""` and queued for the background thumbnailer.
  - `get(item_id: str) -> dict | None`, `version() -> tuple` (changes when any listed source or a thumb changes), `thumb_now(item_id) -> Path` (makes it synchronously; KeyError for an unknown id, ValueError for a broken file), `start()`, `stop()` (the thumbnailer thread: newest `PANEL_MAX` warmed at start; after each batch it calls `on_change`).
- Ids: Tudor's file `"m-" + sha1(name)[:12]`; a store image `"a-" + store_id`; a returned page `"b-" + stem`. Sources: Tudor's folder (flat, `EXTS`, files only, his file's `at` = mtime, `title` = stem); store items with `type == "image"`, kind `look` or `whiteboard`, and no `origin` (`at` = `created`, `title` = caption); `board_dir` files (`source` "smartboard", `title` "Smartboard page", `at` = mtime). Folder scans happen only when the directory's mtime changed (one `stat` per call otherwise).

- [ ] **Step 1: Write the failing tests** in `tests/test_screenshots_library.py` (temp `mine`, `board`, `cache` dirs; a real `ShownStore` in a temp dir; images made with `cv2.imencode`):
  - `test_one_list_newest_first`: two files in `mine` (mtimes 100 and 300 via `os.utime`), one look in the store (created at 200), one page in `board` (mtime 400) → `[i["source"] for i in lib.items()] == ["smartboard", "mine", "look", "mine"]`; labels `"Smartboard", "Screenshot", "Appy", "Screenshot"`; `set(item) == set(ITEM_FIELDS)` for each; ids start `b-`, `m-`, `a-`.
  - `test_store_texts_and_copies_are_not_listed`: a store text item and an image with `origin="m-abc"` → neither listed; a `whiteboard` image is, labelled "Whiteboard".
  - `test_the_folder_is_read_only`: after `items()`, `thumb_now()` and `start()/stop()`, `sorted(os.listdir(mine))` is unchanged and every file's bytes and mtime are the same.
  - `test_no_folder_is_an_empty_list`: `mine_dir` missing → `items() == []`, no exception.
  - `test_odd_files_never_break_the_list`: `junk.png` (text bytes), `half.png` (first 100 bytes of a PNG), `notes.txt`, a sub-directory → `.txt` and the directory aren't listed; the two broken ones are listed with `thumb == ""`; `thumb_now` on them raises ValueError; a good file's thumb exists and is ≤ 256 px on its longest side (`cv2.imread`).
  - `test_listing_never_waits_for_thumbnails`: `thumbnail` fake sleeps 0.5 s per file, 150 files → `items()` returns in under 0.3 s with `len == 120` and all `thumb == ""`; after `start()` and waiting for `on_change`, the newest item's `thumb` is a path that exists.
  - `test_a_rewritten_file_gets_a_new_thumb`: thumb made, file rewritten (new mtime) → `items()[0]["thumb"]` differs and the old one isn't returned.
  - `test_version_moves_only_on_change`: two calls → same; a new file in `mine` → different.
  - In `tests/test_tablet_store.py`: `test_origin_is_kept` (`add_image(..., origin="m-1")["origin"] == "m-1"`, survives a reload of the store; absent when not given).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_screenshots_library tests.test_tablet_store -v` → FAIL (no module).
- [ ] **Step 3: Implement** `thumbs.py`, `library.py` and the `origin` parameter. The thumbnailer is one daemon thread with a deduplicating queue; a failed thumb is remembered by `cache_name` until the file changes (no retry loop on a broken file). Module docstring: what each source is, the ids, read only.
- [ ] **Step 4: Run** the tests → PASS; then the whole suite → PASS.
- [ ] **Step 5: Commit** `screenshots: one library of Tudor's screenshots, Appy's images and smartboard pages`.

### Task 2: Board copies, returned pages, the sent log and the strip

**Files:**
- Modify: `screenshots/library.py`
- Test: `tests/test_screenshots_library.py`

**Interfaces:**
- Consumes: Task 1's `Library`, `fitted_jpeg`, `cache_name`.
- Produces on `Library`:
  - `board_copy(item_id: str) -> Path`: JPEG ≤ `BOARD_SIDE` in `cache/board/<cache_name>.jpg`, made once; KeyError / ValueError as `thumb_now`.
  - `add_board_page(png: bytes) -> dict`: checks the PNG signature and the IHDR size (`png_size(data: bytes) -> tuple[int, int]`, module function, ValueError if not a PNG or a side > `PAGE_SIDE_MAX`), refuses `len > PAGE_MAX` (ValueError "too big"), writes the bytes unchanged to `board_dir/smartboard-YYYYMMDD-HHMMSS.png` (a `-2`, `-3` suffix if taken; `board_dir` made if missing), returns the new item (also `on_change`).
  - `mark_sent(item_id: str, to: str) -> None`: appends `{"id", "to", "at"}` to `cache/sent.json` (newest `SENT_KEEP` kept; written atomically like `ShownStore._save`).
  - `board_strip() -> list[dict]`: `{"id", "title", "label", "at"}` rows, newest first, deduplicated by id, at most `STRIP_MAX`, from the sent log plus the store's SHOWN images (`store.shown()`, `type == "image"`: the id is the item's `origin` if it has one, else `"a-" + id`; `at` from `shown_at`); items that no longer resolve are skipped.
  - `in_strip(item_id) -> bool`.

- [ ] **Step 1: Write the failing tests:**
  - `test_board_copy_is_fitted_and_cached`: a 4000×1000 PNG in `mine` → `board_copy` is a JPEG 2048×512; a second call returns the same path without rewriting it (mtime unchanged).
  - `test_a_page_comes_back`: `add_board_page(png 300×200)` → file in `board_dir` named `smartboard-<14 digits>.png` with the same bytes; `items()[0]["source"] == "smartboard"`, `label == "Smartboard"`; `on_change` called; two pages in the same second get distinct names.
  - `test_page_refusals`: `b"GIF89a…"`, a PNG cut before IHDR, an IHDR saying 50000×10 (crafted bytes), `PAGE_MAX + 1` bytes → each ValueError and `board_dir` stays empty.
  - `test_pages_are_never_pruned`: 30 pages → 30 files remain.
  - `test_the_strip_lists_only_what_was_sent`: three files, one marked sent to "smartboard", one look shown on the tablet (`store.show`), one look kept only → strip ids are exactly the first two, newest first; a store copy with `origin="m-…"` shown on the tablet appears under its origin id once; 12 sends → 8 rows.
  - `test_the_sent_log_survives_a_new_library` (a new `Library` on the same `cache` gives the same strip).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS (module and whole suite).
- [ ] **Step 5: Commit** `screenshots: board copies, pages back from the smartboard, what was sent where`.

### Task 3: Pushes to the smartboard: the pending list, the feed, the hub's side

**Files:**
- Create: `screenshots/smartboard.py`
- Modify: `lab_hub.py` (`UiFeed.push`, `UiFeed.board_replay`, `OVERLAY_ONLY`, `LabHub.add_source`, `LabHub.picture`, `LabHub.smartboard_ack`, `LabHub.smartboard_page`, `LabHub.library/smartboard/on_page` attributes, `DROP_FROM` gains `"screenshot": "workstation", "smartboard": "smartboard"`; module docstring)
- Test: `tests/test_screenshots_smartboard.py`, `tests/test_lab_hub.py` (`FeedTests`, a new `PictureTests`)

**Interfaces:**
- Consumes: `Library.board_copy`, `Library.get`, `Library.in_strip`, `Library.add_board_page`, `Library.mark_sent`.
- Produces:
  - `class Smartboard(path: Path, library, feed_push: Callable[[dict], None] | None = None, clock: Callable[[], float] = time.time)`; `push(item_id: str) -> dict` (the `smartboard_push` message; makes the board copy first, so a broken file raises ValueError before anything is queued; marks it sent; persists; calls `feed_push`); `pending() -> list[dict]` (the messages still unacked, oldest first, dropping those older than `PENDING_MAX_S`; at most `PENDING_MAX`, the oldest dropped first); `ack(ids) -> int` (ValueError unless a list of strings); `servable(item_id) -> bool` (pending or `library.in_strip`).
  - `UiFeed.push(payload: dict) -> None`: a board-only message: numbered like the others, not in the chat history, never sent to the overlay. `UiFeed.board_replay: Callable[[], list[dict]] | None`: appended after `bridge.replay()` in a reset. `OVERLAY_ONLY = ("screenshots", "screenshots_close", "screenshot_sent")`: `on_ui` drops them and a reset's replay leaves them out.
  - `LabHub.add_source(name: str, read: Callable[[], object], every_s: float = REFRESH_S) -> None`; `LabHub.picture(item_id: str, thumb: bool = False) -> Path` (KeyError unless `smartboard.servable`); `LabHub.smartboard_ack(ids) -> int`; `LabHub.smartboard_page(png: bytes) -> dict` (KeyError without a library; calls `on_page(item)` in its own try).

- [ ] **Step 1: Write the failing tests:**
  - `test_push_then_ack` (`tests/test_screenshots_smartboard.py`): `push(id)` returns `{"type": "smartboard_push", "id": "p-…", "item": id, "title": …, "at": …}` (id matches `^p-[0-9a-f]{8}$`), `feed_push` got the same dict, `pending()` holds it, `servable(id)` is True; `ack([that id]) == 1` → `pending() == []`, still servable (now in the strip); `ack("x")` raises ValueError.
  - `test_pending_survives_restart_and_expires`: push, new `Smartboard` on the same file → same pending; clock + 24 h + 1 s → `pending() == []`; 12 pushes → 10 pending, the first two gone.
  - `test_a_broken_file_is_not_queued`: `push` of a junk `.png` raises ValueError and `pending() == []`.
  - `test_a_pruned_look_is_still_served`: push a look, then 25 more looks into the store (it prunes to 20) → `LabHub.picture(id)` still returns the cached board copy.
  - In `FeedTests`: `test_board_only_messages` (`feed.push(m)` → a `wait` from the last seq returns `[m]`; the bridge's overlay clients got nothing: a tap list on the bridge sees nothing, and a reset's history doesn't hold it); `test_pending_pushes_ride_every_reset` (`board_replay` returns `[m]` → two resets both end with `m`); `test_overlay_only_never_reaches_the_board` (`ui.emit({"type": "screenshots", ...})`, `screenshot_sent`, `screenshots_close` → not in `wait` results, and a `last_screenshots` replayed by the bridge isn't in a reset either).
  - `PictureTests`: `picture(id)` 404s (KeyError) for a library item never sent, serves the board copy once pushed, `thumb=True` serves the thumb; `add_source("pictures", …)` puts `cards["pictures"]` in the snapshot after `refresh(force=True)`; `smartboard_page(png)` calls `on_page` once with the item, and an `on_page` that raises doesn't fail it.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_screenshots_smartboard tests.test_lab_hub -v` → FAIL.
- [ ] **Step 3: Implement.** `pending.json` written atomically; ids `"p-" + secrets.token_hex(4)`.
- [ ] **Step 4: Run** → PASS, whole suite → PASS.
- [ ] **Step 5: Commit** `smartboard: pushes the board acknowledges, through the feed it already reads`.

### Task 4: The tablet server's routes for the board

**Files:**
- Modify: `tablet/server.py` (`guard`, `PNG_POSTS`, `_raw_body`, routes; docstring)
- Test: `tests/test_tablet_server.py` (`GuardTests`), `tests/test_lab_hub.py` (`RouteTests`)

**Interfaces:**
- Consumes: `LabHub.picture`, `LabHub.smartboard_ack`, `LabHub.smartboard_page`, `PAGE_MAX` from `screenshots.library` (imported inside the route so the server doesn't load OpenCV at import).
- Produces: `PNG_POSTS = ("/api/tablet/hub/smartboard/page",)`; `guard()` requires `image/png` for those paths (415 `"send a PNG"`) and JSON for every other POST, as before. `_Handler._raw_body(max_bytes: int) -> bytes` (Content-Length digits only; over `max_bytes` → answer 413 `"the page is too big"` and close the connection without reading the body). Routes: `GET /api/tablet/hub/pictures/<id>` and `/<id>/thumb` (regex `/api/tablet/hub/pictures/([\w-]+)(/thumb)?`, served with `_file`), `POST /api/tablet/hub/smartboard/ack`, `POST /api/tablet/hub/smartboard/page` (the PNG route reads `_raw_body` instead of `_body`, before the JSON body is read). 404 for all of them without a hub or a smartboard.

- [ ] **Step 1: Write the failing tests:**
  - `GuardTests.test_only_the_page_route_takes_a_png`: POST `image/png` to `/api/tablet/hub/smartboard/page` from a paired LAN peer → None; to `/api/tablet/hub/ui` → 415; `application/json` to the page route → 415 `"send a PNG"`; unpaired LAN → 401; another Origin → 403.
  - `RouteTests.test_the_picture_routes`: hub with a real `Library` + `Smartboard` (temp dirs, a 3000×1500 PNG in `mine`) → `/pictures/<id>` 404 before a push; after `push`, 200 `image/jpeg` decoding to 2048×1024; `/thumb` 200 and ≤ 256 px; `POST /smartboard/ack {"ids": [push id]}` → `(200, {"ok": True, "acked": 1})`; `{"ids": "x"}` → 400.
  - `RouteTests.test_page_upload_refusals`: PNG bytes with `image/png` → 201 `{"ok": True, "id": "b-…"}` and the file is in `board_dir`; GIF bytes → 400; Content-Length `PAGE_MAX + 1` (send only the headers and a few bytes) → 413 and nothing saved; a crafted IHDR 50000×10 → 400; without a smartboard (`lab_hub.smartboard = None`) → 404.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS, whole suite → PASS.
- [ ] **Step 5: Commit** `tablet server: the smartboard's pictures, acks and pages back`.

### Task 5: The panel's messages and one way to send

**Files:**
- Create: `screenshots/panel.py`, `screenshots/send.py`
- Modify: `ui_bridge.py` (`SEND_TO`, `screenshots`, `screenshots_close`, `screenshot_sent`, `last_screenshots` in `replay`, three `handle` branches, three callbacks), `tablet/hub.py` (`_age_note(kind, item, where="on the tablet")`: the notes say `where`; default keeps today's text)
- Test: `tests/test_ui_bridge.py`, `tests/test_screenshots_panel.py`

**Interfaces:**
- Consumes: `Library.items/get/version/mark_sent/board_copy`, `Smartboard.push`, `ShownStore.show/add_image(origin=)`.
- Produces:
  - `ui_bridge.SEND_TO = ("smartboard", "tablet")`; `UiBridge.screenshots(items: list, selected: str | None)`, `screenshots_close()`, `screenshot_sent(item_id: str, to: str, error: str | None = None)`; callbacks (plain attributes, settable after construction) `on_screenshot_select(id: str)`, `on_screenshot_send(id: str, to: str)`, `on_screenshots_closed()`. `replay()` appends `last_screenshots or {"type": "screenshots_close"}` after the usage card's entry. Malformed messages are ignored (non-string id, `to` not in `SEND_TO`).
  - `class Panel(ui, library, poll_s: float = PANEL_POLL_S)`: `open() -> int` (emits `screenshots` with `library.items()` and the selection, starts polling `library.version()`; returns the count), `close()` (emits `screenshots_close`, forgets the selection, stops polling), `closed()` (the ✕: same, without emitting), `select(item_id)` (only a listed id, only while open), `selected() -> dict | None` (None when closed), `refresh()` (re-emits while open when `version()` moved; `Library.on_change` calls it), `sent(item_id, to, error=None)`, `is_open` property.
  - `class Sender(library, tablet=None, smartboard=None)`: `send(item_id: str, to: str) -> dict`: `{"sent": to, "id", "title", "note"}` or `{"error"}`. Smartboard: `smartboard.push`, note `"It's on the smartboard now."` (it doesn't wait for the board). Tablet: an `a-` item → `tablet.store.show(store_id)`; any other → `tablet.store.add_image("screenshot" | "smartboard", path, caption=title, show=True, origin=item_id)` (kind by source); then `library.mark_sent(id, "tablet")`, note `"It's on the tablet now."`. Errors: unknown id, a broken file, `"The smartboard isn't set up."`, `"The tablet isn't set up."`.

- [ ] **Step 1: Write the failing tests:**
  - `tests/test_ui_bridge.py`: `test_screenshots_panel_replays_while_open` (after `screenshots([...], "m-1")` a new WebSocket client's replay holds that payload; after `screenshots_close()` it holds `{"type": "screenshots_close"}`); `test_screenshot_messages_reach_their_callbacks` (`handle` of select/send/closed calls each callback with the right args; `{"type": "screenshot_send", "id": "m-1", "to": "fridge"}` and `{"type": "screenshot_select", "id": 3}` call nothing; `screenshots_closed` clears `last_screenshots`).
  - `tests/test_screenshots_panel.py` (fake ui recording emits, real `Library` in temp dirs, fake smartboard and a real `Tablet` on a temp dir): `test_open_lists_and_close_hides`; `test_select_only_a_listed_item_while_open`; `test_closing_forgets_the_selection` (select, `close()` → `selected() is None`; same through `closed()`); `test_refresh_only_when_something_changed` (no emit for an unchanged version; a new file → one emit); `test_send_to_the_smartboard` (push called with the id; `sent` log holds it); `test_send_his_screenshot_to_the_tablet` (a new SHOWN item with kind `screenshot`, `origin` the id; the library still lists the file once); `test_send_a_look_to_the_tablet` (`store.show` of the same store id, no new item); `test_send_errors` (unknown id, smartboard None, tablet None).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS, whole suite (the tablet's `_age_note` texts unchanged for the tablet) → PASS.
- [ ] **Step 5: Commit** `screenshots: the panel's messages and one send for every way of asking`.

### Task 6: Voice: open/close the panel, `send_screenshot`, the forced call

**Files:**
- Create: `screenshots/voice.py`
- Modify: `tools.py` (`SCREENSHOT_TOOL_SCHEMAS`, `set_screenshots`, `send_screenshot`, `screenshot_send_call` in `forced_call` right after the Claude-usage check and before `whiteboard_call`, `TOOL_MAP`; `_look_and_show(said)` becomes `_look_then(said: str, send: Callable[[], dict], where: str) -> str`, `show_on_tablet` passing `lambda: json.loads(_tablet.show("last_look"))` and `"on the tablet"`)
- Test: `tests/test_screenshots_voice.py`

**Interfaces:**
- Consumes: `Panel.open/close/is_open/selected`, `Sender.send`, `tablet_look_wanted`, `look`, `Tablet._age_note(..., where=)`, `tablet.voice._LEAD`/`_END` (import them).
- Produces:
  - `screenshots.voice.route(text: str, panel) -> tuple[str, str] | None`: open ("open/show/bring up/pull up my|the screenshots [panel]", "where are my screenshots") → `("Here are your screenshots.", "happy")`, or `("There aren't any screenshots yet.", "neutral")` when `open()` returns 0 (it still opens); close ("close/hide/put away my|the screenshots [panel]", "put my|the screenshots away") → `("Put away.", "neutral")`, or `("They're already put away.", "neutral")` when it wasn't open. Anything else → None.
  - `tools.send_screenshot(to: str = "") -> str` (JSON): no screenshots → `{"error": "Screenshots aren't set up."}`; `to` not in `SEND_TO` → error; the turn's words don't name the smartboard or the tablet (`_SEND_NAMED = r"\bsmart\s?-?boards?\b|\btablet\b"`) → `{"error": "He didn't ask to send anything to the smartboard or the tablet: nothing was sent."}`; a selection in the open panel and words that don't name the screen or a new screenshot (`_NAMES_SCREEN`: screen(s)/monitor(s)/desktop/window, or take/grab/snap/make a [new|fresh] screenshot) → `Sender.send(selected id, to)` plus `"selected": true`; else `to == "tablet"` → `show_on_tablet("last_look")` (today's behaviour, untouched); else (smartboard) the same choice `show_on_tablet` makes: `tablet_look_wanted(...)` → `"robot"` error, `"look"` → `_look_then(said, <push the new look>, "on the smartboard")`, None → push the newest kept look with `_age_note("look", item, where="on the smartboard")` merged into the result; no look at all → `NO_LOOK`.
  - `tools.screenshot_send_call(text: str) -> ForcedCall | None`: `_SEND_TO` (a send verb: send/put/throw/move/push/stick/pop/drop/share/show/beam/toss/get, then to/on/onto/over to/up on [the|my] smartboard|smart board|smart-board|tablet) and not `_SEND_NOT` (don't/do not/never/did you/have you/was it/is it) → `ForcedCall("send_screenshot", {"to": "smartboard"}, pinned=("to",))`; the tablet only while the panel has a selection (without one, today's model route and `show_on_tablet` stay as they are). None while screenshots are off.
  - Schema (under 400 chars, like the others): name `send_screenshot`, `to` enum `["smartboard", "tablet"]`, required; description: "Send a screenshot to the Lab Hub's smartboard (the board on the TV) or the workbench tablet, only when Tudor asks: the one he selected in his screenshots panel, else the screen as it is now, else the last one you looked at."

- [ ] **Step 1: Write the failing tests** (`tests/test_screenshots_voice.py`; `StoreLook`-style fake looker as in `tests/test_tablet_wiring.py`, a real `Tablet`, a real `Library`/`Panel` on temp dirs, a recording fake `Smartboard`; `tearDown` resets `tools.set_screenshots(None)`, `set_tablet(None)`, `set_look(None)`, two `new_turn("")`):
  - `test_open_and_close_phrasings`: "open my screenshots", "Appy, show me my screenshots please", "bring up the screenshots panel", "where are my screenshots?" open; "close the screenshots", "put my screenshots away", "hide the screenshots panel" close; "take a screenshot", "what's in my screenshots folder called?", "close the desk" → None.
  - `test_forced_send_phrasings`: "send it over to the smartboard", "look at this and send it over to the smartboard", "put this on the smart board", "throw it on the smart-board please" → `send_screenshot {to: smartboard}`; "don't send it to the smartboard", "did you send it to the smartboard?" → not forced; "send it to the tablet" → not this route without a selection, `{to: tablet}` with one; "grab the whiteboard" is still `whiteboard_call`'s (the order).
  - `test_selected_one_goes`: panel open, select a file → `send_screenshot("smartboard")` pushes that id, no look taken (`looker.calls == []`), result has `"selected": true`.
  - `test_selected_but_he_names_the_screen`: selection + "take a new screenshot and send it to the smartboard" → a look is taken and the new look is pushed.
  - `test_after_closing_send_means_the_screen`: select, close the panel, then "look at this and send it over to the smartboard" → a new look pushed, not the old selection.
  - `test_look_and_send_to_the_smartboard`: no selection, old look 89 min ago, "look at this and send it over to the smartboard" → one look, the new one pushed, note says it was just taken and "on the smartboard".
  - `test_kept_look_says_its_age`: no selection, "send the last screenshot to the smartboard" with an 89-min-old look → that one pushed, result `stale: true`, note says how old.
  - `test_not_asked_means_not_sent`: turn "what do you think of this?" → `send_screenshot("smartboard")` errors and nothing is pushed (the anti-goal).
  - `test_tablet_without_selection_is_todays_path`: "look at this and send it to the tablet" via `send_screenshot("tablet")` → same result as `show_on_tablet("last_look")` (the tablet's SHOWN top is the new look).
  - The existing `tests/test_tablet_wiring.py` (`FreshLookTests`) must still pass unchanged.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_screenshots_voice tests.test_tablet_wiring -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS, whole suite → PASS.
- [ ] **Step 5: Commit** `screenshots: open and close by voice, send_screenshot to the smartboard or the tablet`.

### Task 7: Wiring, the line for a page that comes back, docs, version

**Files:**
- Modify: `screenshots/__init__.py` (`build`, `Screenshots`, `GOT_PAGE_TURN`), `main.py`, `CLAUDE.md`, `PROTOCOL.md`, `README.md` (a short "Screenshots" paragraph if README lists features by section), `WHATS_NEW.md`, `VERSION`
- Test: `tests/test_screenshots_wiring.py`

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `screenshots.build(env, *, ui, tablet=None, say: Callable[[str], None] | None = None, cache: Path = CACHE) -> Screenshots | None` (None with `APPY_SCREENSHOTS=0`; dirs from `APPY_SCREENSHOTS_DIR` / `APPY_SMARTBOARD_DIR`, else the defaults). `Screenshots` has `library`, `panel`, `sender`, `smartboard` (None until `attach_hub`), `start()`, `stop()`, `attach_hub(hub)`: makes the `Smartboard` with `hub.feed.push` (None without a feed), sets `hub.library`, `hub.smartboard`, `hub.on_page`, `hub.feed.board_replay = smartboard.pending`, `hub.add_source("pictures", lambda: {"items": library.board_strip()}, 5.0)`, and `sender.smartboard`. `build` sets `ui.on_screenshot_select = panel.select`, `ui.on_screenshot_send = <send, then panel.sent(id, to, result.get("error"))>`, `ui.on_screenshots_closed = panel.closed`.
  - `GOT_PAGE_TURN = "[tablet] A page from the Lab Hub's smartboard just came back to the workstation; it's at the top of his screenshots panel. Tell him in one short line, e.g. \"Got the smartboard.\" No greeting."` (`on_page` calls `say(GOT_PAGE_TURN)` and `panel.refresh()`).
  - main.py: `shots = shots_pkg.build(os.environ, ui=ui, tablet=tablet, say=lambda t: queue_self_started("tablet", t) if presence.is_present() and tools.current_mode() != "focus" else None)` after the looker and before the `Agent` (its schemas add `tools.SCREENSHOT_TOOL_SCHEMAS` when `shots`), `tools.set_screenshots(shots)`, `shots.start()`; after the Lab Hub block `if shots and lab_hub: shots.attach_hub(lab_hub)`; the code routes become `tablet_route(...) or claude.route(...) or (shots and shots_route(user_input, shots.panel))`; `shots.stop()` beside `lab_hub.stop()`.

- [ ] **Step 1: Write the failing tests** (`tests/test_screenshots_wiring.py`; a `UiBridge` with a tap list, a real `Tablet` and `LabHub` from `lab_hub.build({}, version="jv", tablet=t, parse=…)` with a `UiFeed`, temp dirs through `env`):
  - `test_off_switch`: `APPY_SCREENSHOTS=0` → None.
  - `test_drag_onto_a_target_sends_and_reports`: `ui.handle({"type": "screenshot_send", "id": <mine id>, "to": "smartboard"})` → the feed's next `wait` holds a `smartboard_push` for that id, and the taps saw `{"type": "screenshot_sent", "id": …, "to": "smartboard", "error": None}`.
  - `test_a_page_back_is_said_once_and_listed`: `hub.smartboard_page(png)` → `say` called once with `GOT_PAGE_TURN`; with the panel open the taps saw a new `screenshots` whose first item is that page.
  - `test_the_strip_card`: after a send, `hub.refresh(force=True)` → `snapshot()["cards"]["pictures"]["items"][0]["id"]` is the sent id.
  - `test_the_board_cannot_send`: `hub.feed.act({"type": "screenshot_send", …})` raises ValueError (not in `UI_ACTIONS`).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** `build`/`attach_hub` and the main.py lines (no test drives main.py; check it with `python -c "import main"` and a read of the diff).
- [ ] **Step 4: Docs.** PROTOCOL.md: the three backend messages and three UI messages (the tables, in the existing style), the `UiFeed` board-only `smartboard_push` and `OVERLAY_ONLY`, the snapshot's `pictures` card, the four routes and the `image/png` exception in the server's guard paragraph. CLAUDE.md: a "Screenshots" section (the package's files, what each does; the folder read only; boards kept in `~/Pictures/Smartboard`; tests never reach a real clipboard, screen, board or tablet). WHATS_NEW `## jv4.6.3` at the top, a few plain lines Appy can retell (his screenshots panel opens and closes by voice; "send it over to the smartboard" works like the tablet, with the selected one first; pages drawn on the smartboard come back to the panel and he says so). VERSION `jv4.6.3`.
- [ ] **Step 5: Run** the whole suite → PASS (paste the summary line into the PR). `git grep -nE "/home/|192\.168\.|\.local\b" -- screenshots tests/test_screenshots_* WHATS_NEW.md` → nothing but `~`-relative defaults.
- [ ] **Step 6: Commit** `screenshots: wired into Appy; docs; jv4.6.3`. Push `feat/screenshots` and open the PR (base `main`): what, the interfaces above for PR 2 and lab-hub, the decisions in "Constants", how it was tested (the suite's summary line), what's left (PR 2 draws the panel; lab-hub shows the pictures). Body ends with "🤖 Generated with [Claude Code](https://claude.com/claude-code)". Don't merge.

## Tudor's answers (2026-12-21), overriding anything above
- Copies of pictures sent to the board are **PNG**, not JPEG (CAD line art stays crisp); still at most 2048 px wide.
- When the board is full (30 pictures or 150 MB) it refuses the new one with a note on the TV **and Appy tells Tudor** (the ack carries the reason; Appy says one short line, e.g. "The smartboard is full: clear some pictures first."), never silently dropping the oldest.
- The exported page is ink and pictures on **black with no grid**, as the board looks.
