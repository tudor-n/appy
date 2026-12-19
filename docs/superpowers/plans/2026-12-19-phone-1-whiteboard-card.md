# Phone v1, PR 1: the whiteboard card on the laptop — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every whiteboard result (from Dummy's camera today, from the phone after PR 2) pops out as a sticky card next to Appy on the laptop overlay, with the cleaned photo, the title, the counts, where it was filed, and Open / Copy buttons.

**Architecture:** `whiteboard/job.py` gets a `card` callback that it calls at the end of `deliver` / `_deliver_unreadable` with a plain dict. `main.py` wires that to a new `UIBridge.whiteboard_card`, which sends a `widget: "whiteboard"` message and replays it to overlays that connect later, like the sticky usage card. In `appy-ui` a new `CardKind::Whiteboard` draws it (`whiteboard.rs`). Open and photo clicks run `xdg-open` from the overlay. Copy reads the saved Markdown file and puts it on the GTK clipboard. A click elsewhere on the card sends `whiteboard_card_closed`.

**Tech Stack:** Python 3 (stdlib `unittest`), Rust + GTK4 (`serde`, `gtk4`).

**Spec:** `docs/superpowers/specs/2026-12-19-phone-app-design.md` (section "The whiteboard card on the laptop").

## Global Constraints

- Version `jv4.6.0` in `VERSION`, with a `WHATS_NEW.md` entry in the same style as the existing ones.
- PROTOCOL.md documents every new message. `tests/test_protocol.py` checks Python and Rust agree.
- Tests never open a camera, call the Mac or spawn `xdg-open`.
- The card is sticky: it stays until clicked away and is replayed to an overlay that connects later.
- Run everything with `.venv/bin/python -m unittest discover -s tests -t .` and `cd appy-ui && cargo test`.

## Review Focus

1. **A second whiteboard result while a card is up:** the new card replaces the old one in place. It doesn't stack. → test in Task 2 (`test_a_new_card_replaces_the_old`) and Task 3 (`whiteboard_card_replaces_in_place`).
2. **The photo or Markdown file deleted before the card is clicked:** Open shows nothing and nothing crashes. Copy puts nothing on the clipboard and the card's footer says "file's gone". → Task 3 (`copy_of_a_missing_file_is_none`).
3. **An unreadable board:** the card shows the photo and "couldn't read most of it", with no counts, Open or Copy (nothing was saved as Markdown). → Task 1 (`test_unreadable_card`), Task 3 (`parses_unreadable_whiteboard_card`).
4. **The overlay restarting while a card is up:** the card comes back. After a click it doesn't. → Task 2.
5. **A desk that's off or unreachable:** the card says "not filed" instead of a project. → Task 1 (`test_card_when_not_filed`).

---

### Task 1: The whiteboard job reports a card

**Files:**
- Modify: `whiteboard/job.py` (`Whiteboard.__init__`, `deliver`, `_deliver_unreadable`, `_keep`)
- Test: `tests/test_whiteboard_job.py`

**Interfaces:**
- Produces: `Whiteboard(..., card: Callable[[dict], None] | None = None)`. It's called once per delivered capture (not on `NotABoard`, `CaptureError` or `ReadFailed`) with:
  `{"title": str, "photo": str (absolute path of the cleaned JPEG), "md": str | None (absolute path), "todos": int, "diagrams": int (drawn + undrawn + unread), "project": str | None (the desk's title, None when not filed), "filed": bool, "unreadable": int, "unreadable_board": bool, "at": "HH:MM"}`.
- Produces: the cleaned photo kept beside the raw one as `<stem>-clean.jpg` (JPEG q90, from `cap.clean`).

- [ ] **Step 1: Write the failing tests** in `JobTests` (`make()` gains `card=self.cards.append`, with `self.cards = []` in `setUp`)

```python
def test_a_good_board_sends_one_card(self):
    self.make().start("fifi")
    (card,) = self.cards
    self.assertEqual(card["title"], "Fifi plan")
    self.assertEqual(card["todos"], 2)
    self.assertEqual(card["diagrams"], 2)
    self.assertEqual(card["project"], "Fifi")      # FakeDesk's title for "fifi"
    self.assertTrue(card["filed"])
    self.assertFalse(card["unreadable_board"])
    self.assertTrue(card["photo"].endswith("-clean.jpg"))
    self.assertTrue(Path(card["photo"]).exists())
    self.assertTrue(Path(card["md"]).read_text().startswith("# Whiteboard, 12 Dec"))

def test_unreadable_card(self):        # reuse test_a_mostly_unreadable_board_isnt_filed_but_is_shown's setup
    ...
    (card,) = self.cards
    self.assertTrue(card["unreadable_board"])
    self.assertIsNone(card["md"])
    self.assertFalse(card["filed"])

def test_card_when_not_filed(self):
    self.make(desk=None).start("fifi")
    (card,) = self.cards
    self.assertFalse(card["filed"])
    self.assertIsNone(card["project"])

def test_no_card_for_not_a_board_or_a_capture_error(self):
    # NOT_A_BOARD reading, and a camera raising CaptureError: self.cards stays []

def test_a_failing_card_callback_doesnt_stop_the_line(self):
    # card=lambda c: 1/0 -> the result turn is still queued, and "[whiteboard]" is in stdout
```

- [ ] **Step 2: Run them and check they fail**

Run: `.venv/bin/python -m unittest tests.test_whiteboard_job -v`
Expected: the five new tests FAIL (`unexpected keyword argument 'card'`).

- [ ] **Step 3: Implement.** Add the `card` parameter. Keep the cleaned photo in `_keep`'s folder as `<stem>-clean.jpg`. Build the dict at the end of `deliver` (from `filed` and `cap`) and `_deliver_unreadable`. Call it inside `try/except Exception` that prints `[whiteboard] card failed: …`. `at` comes from a new `now: Callable[[], datetime] = datetime.now` constructor parameter, formatted `%H:%M`.

- [ ] **Step 4: Run the whole job suite**

Run: `.venv/bin/python -m unittest tests.test_whiteboard_job tests.test_whiteboard_wiring -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add whiteboard/job.py tests/test_whiteboard_job.py
git commit -m "feat(whiteboard): report each result as a card"
```

### Task 2: The bridge sends and replays the card; PROTOCOL.md

**Files:**
- Modify: `ui_bridge.py` (new `last_whiteboard`, `whiteboard_card`, the connect replay, the `whiteboard_card_closed` inbound)
- Modify: `main.py` (pass `card=ui.whiteboard_card` to `whiteboard_pkg.build(...)`)
- Modify: `PROTOCOL.md` (the `widget: "whiteboard"` row, `whiteboard_card_close`, `whiteboard_card_closed`)
- Test: `tests/test_ui_bridge.py`, `tests/test_whiteboard_wiring.py`

**Interfaces:**
- Consumes: Task 1's card dict.
- Produces: `UIBridge.whiteboard_card(card: dict) -> None` emits `{"type": "widget", "widget": "whiteboard", **card}` and keeps it as `last_whiteboard`. On connect it replays `last_whiteboard or {"type": "whiteboard_card_close"}`. The inbound `{"type": "whiteboard_card_closed"}` clears it.

- [ ] **Step 1: Write the failing tests** (follow the existing usage card tests in `tests/test_ui_bridge.py`)

```python
def test_whiteboard_card_is_sent_and_replayed(self):
    # whiteboard_card({...}) -> emitted payload has widget == "whiteboard"; a client connecting
    # afterwards receives the same payload
def test_a_new_card_replaces_the_old(self):
    # two cards -> last_whiteboard is the second; a new client gets only the second
def test_closed_card_isnt_replayed(self):
    # inbound whiteboard_card_closed -> a new client gets {"type": "whiteboard_card_close"}
```

and in `tests/test_whiteboard_wiring.py`, assert that `main` builds the job with `card` bound to the bridge's `whiteboard_card` (in the same way that file checks the other wiring).

- [ ] **Step 2: Run them and check they fail.** Run: `.venv/bin/python -m unittest tests.test_ui_bridge tests.test_whiteboard_wiring -v`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement** in `ui_bridge.py` and `main.py`, following `usage_card` (sticky branch only). Add the PROTOCOL.md rows with the field list from Task 1.

- [ ] **Step 4: Run them and check they pass.** Same command. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add ui_bridge.py main.py PROTOCOL.md tests/test_ui_bridge.py tests/test_whiteboard_wiring.py
git commit -m "feat: send the whiteboard card to the overlay and replay it"
```

### Task 3: The overlay draws the card

**Files:**
- Create: `appy-ui/src/whiteboard.rs` (`WhiteboardCardUi`)
- Modify: `appy-ui/src/protocol.rs` (`Widget::Whiteboard(WhiteboardCard)`, `BackendEvent::WhiteboardCardClose`, `ClientEvent::WhiteboardCardClosed`, parse tests)
- Modify: `appy-ui/src/card.rs` (`CardKind::Whiteboard`, index 4, `ALL` grows to 5, `times_out` false for it)
- Modify: `appy-ui/src/ui.rs`, `appy-ui/src/tick.rs`, `appy-ui/src/events.rs`, `appy-ui/src/controls.rs`, `appy-ui/src/main.rs`, `appy-ui/src/style.css` (placement, show and close, the click → `WhiteboardCardClosed`, like `CardKind::Usage` in each)
- Test: `tests/test_protocol.py` (Python–Rust drift), the Rust tests in `protocol.rs` and `whiteboard.rs`

**Interfaces:**
- Consumes: Task 2's wire format.
- Produces: `pub struct WhiteboardCard { title: String, photo: String, md: Option<String>, todos: u32, diagrams: u32, project: Option<String>, filed: bool, unreadable: u32, unreadable_board: bool, at: String }`. Each field is `#[serde(default)]`.
- Produces: `pub fn summary(card: &WhiteboardCard) -> Vec<String>`, the card's text lines. `pub fn copy_text(md: Option<&str>) -> Option<String>` reads the file, or None.

Layout (spec):

```
┌──────────────────────────────┐
│ ▣ Whiteboard · 14:02         │
│ ┌──────────────────────────┐ │
│ │   cleaned board photo    │ │   ← gtk4::Picture, ~240 px wide, click: xdg-open photo
│ └──────────────────────────┘ │
│ Fifi wiring plan             │
│ 3 to-dos · 1 diagram         │
│ filed under Fifi             │
│ [ open ]   [ copy ]          │
└──────────────────────────────┘
```

- [ ] **Step 1: Write the failing Rust tests**

```rust
#[test] fn parses_whiteboard_card()            // full JSON -> Widget::Whiteboard with every field
#[test] fn parses_unreadable_whiteboard_card() // {"widget":"whiteboard","title":"","photo":"/x.jpg","md":null,"unreadable_board":true}
#[test] fn whiteboard_close_round_trip()       // "whiteboard_card_close" in, ClientEvent::WhiteboardCardClosed out as {"type":"whiteboard_card_closed"}
// whiteboard.rs
#[test] fn summary_lines() // todos 3, diagrams 1, project "Fifi" -> ["3 to-dos · 1 diagram", "filed under Fifi"];
                            // todos 1, diagrams 0 -> ["1 to-do"]; filed false -> "not filed";
                            // unreadable 2 -> adds "2 parts unreadable"; unreadable_board -> ["couldn't read most of it"]
#[test] fn copy_of_a_missing_file_is_none()    // copy_text(Some("/nonexistent.md")) == None; copy_text(None) == None
#[test] fn whiteboard_card_replaces_in_place()  // in events.rs's existing test style: two cards -> one CardKind::Whiteboard slot, the second's title
```

and in `tests/test_protocol.py`:

```python
def test_whiteboard_card_matches_rust_widget(self):
    # the keys of a card from Task 1 == rust_struct_fields("WhiteboardCard")
```

- [ ] **Step 2: Run them and check they fail.** Run: `cd appy-ui && cargo test` and `.venv/bin/python -m unittest tests.test_protocol -v`. Expected: FAIL (no `WhiteboardCard`).

- [ ] **Step 3: Implement** the protocol types, then `whiteboard.rs` (a `CardShell::with_size(260, -1)`, `gtk4::Picture` from the file, labels from `summary`). Wire it in each file where `CardKind::Usage` is handled. Buttons: Open runs `gio::AppInfo::launch_default_for_uri` on the `md` file URI. Copy uses `copy_text` + `widget.clipboard().set_text`, and the footer says "copied" for 2 s or "file's gone". Open and Copy are hidden when `md` is None. A click on the card outside the buttons dismisses it and sends `WhiteboardCardClosed`.

- [ ] **Step 4: Run all tests**

Run: `cd appy-ui && cargo test && cd .. && .venv/bin/python -m unittest discover -s tests -t .`
Expected: all PASS.

- [ ] **Step 5: Live check.** Run `dev/mock_backend.py` with a whiteboard card added (send the Task 1 dict with a real JPEG path), start `appy-ui`, and check that the card pops out, the photo and Open open, Copy copies, and a click closes it. Restart `appy-ui` with the card up, and it comes back.

- [ ] **Step 6: Commit**

```bash
git add appy-ui tests/test_protocol.py dev/mock_backend.py
git commit -m "feat(ui): the whiteboard card"
```

### Task 4: Version and notes

**Files:** Modify `VERSION` (`jv4.6.0`), `WHATS_NEW.md`, `CLAUDE.md` (the Whiteboard paragraph: "the `card` callback → the overlay's whiteboard card").

- [ ] **Step 1:** Edit the three files. Run `.venv/bin/python -m unittest tests.test_startup -v` (it reads `VERSION`). Expected: PASS.
- [ ] **Step 2: Commit** `git commit -am "chore: jv4.6.0, the whiteboard card"`.
