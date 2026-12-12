# Appy 4.5 PR 2: screen sight (look, activity, apps). Implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Appy looks at the screen when asked (`look`), knows which app Tudor is in (a KWin watcher, a `now:` hint on his turns, an API for PR 3's "is he looking at that Claude session"), and opens, closes and lists apps (`apps`).

**Architecture:** A KWin script (`kwin_scripts/activity.js`) loaded at startup over `org.kde.kwin.Scripting` calls a D-Bus service Appy owns (`org.appy.Activity`, jeepney, its own thread) with one JSON string per event. `activity.py` turns events into the current app/project, the open windows, today's totals and the hint. `look.py` captures with Spectacle, crops with the watcher's screen geometry, and asks Gemma for a description in a side call. `apps.py` indexes `.desktop` entries, launches, and closes through one-shot KWin scripts. `tools.py` gets two schemas, two forced routes, and setters; `main.py` wires it.

**Tech Stack:** Python stdlib, jeepney 0.9 (already a dependency), OpenCV (already), the OpenAI client (already), KWin JS scripting, `spectacle`, `kstart`/`gtk-launch`, `kscreen-doctor` (fallback only).

**Spec:** `docs/superpowers/specs/2026-12-12-vision-design.md`, Piece 2 sections 2a, 2b, 2d (2c is PR 5).

## Global Constraints

- `APPY_LOOK=0` removes the `look` tool and its route; `APPY_ACTIVITY=0` loads no KWin script, owns no D-Bus name, and gives no hint (then `apps` can only open).
- Look side call: reasoning `none`, `max_tokens` 250, timeout 20 s; description kept to ≤ 120 words; the image never enters the chat history.
- Look capture: `spectacle -b -n -f -o <file>` cropped to the active window's output; `-a` for `window`; full resolution (no downscale of a single screen).
- Looks kept: the last **20** in `~/.local/share/appy/looks/`; each also stored in the tablet store as kind `"look"` with `show=False`.
- Activity data: `~/.local/share/appy/activity/<date>.json` (daily totals only, never captions); the day starts at 05:00.
- Privacy: browser captions dropped at ingest; password managers, private/incognito windows and `APPY_ACTIVITY_PRIVATE` entries dropped entirely; nothing in 2b takes a screenshot.
- Apps: never force-kill; never close Appy's own terminal (pid ancestry) or overlay (`dev.appy.overlay`).
- Tool schemas short. No change to the system prompt; the activity line is a `hint`.
- Tests never touch the real session D-Bus, KWin, Spectacle, the Mac or `/proc` of real processes they don't create (fake `/proc` trees as dicts).

## Decisions made here (Tudor was away; noted for review)

1. **Modules:** top-level `kwin.py`, `activity.py`, `look.py`, `apps.py` (the spec names `activity.py`), JS in `kwin_scripts/`.
2. **One JSON string per KWin event** (`Event(s)`): callDBus types JS numbers loosely, a string is unambiguous.
3. **Screen geometry from the KWin script** (`workspace.screens`, logical geometry and `devicePixelRatio`), `kscreen-doctor -o` only when the watcher is off. Measured: `-f` gives a 6912×2160 image for a 3456×1080 logical desktop (Spectacle renders at scale 2), so the crop factor is image width ÷ logical width, then the crop is resized to the output's physical size (1920×1080 for both).
4. **`screens` sends one image**, both screens side by side, scaled to at most 3840 px wide.
5. **Launch with `kstart --application <id>`**, `gtk-launch <id>` only if `kstart` is missing; both started in a new session. kstart puts the app in its own systemd scope, so Ctrl+C in Appy's terminal or closing it doesn't take the app down (a gtk-launch child sits in Appy's process group).
6. **"Open X" when X is already open brings its window to the front** (a one-shot KWin script setting `workspace.activeWindow`), instead of a second instance.
7. **Overlay and other non-normal windows** (layer-shell, panels) don't change the current app when they take focus.
8. **The newest `look` result is never pruned** by `prune_old_tool_outputs` (older ones are), so "what was the error again?" works a few turns later.
9. **The `now:` hint** reads `[On his screen now: Claude Code on appy, 40 min. Background only: don't recite it.]`; no captions ever.
10. **Idle time:** time accrues (30 s ticks) only while `counting()` is true; main passes presence's `is_present`.

## Interfaces later PRs use (exact)

```python
# activity.py
class Activity:
    def is_looking_at(self, cwd: str | None = None, pid: int | None = None) -> bool: ...
        # PR 3: the active window is the terminal/editor a Claude Code session runs in. `pid`
        # (the claude process: appy-hook's os.getppid()) is exact; `cwd` alone can't tell two
        # windows on the same repo apart. The caller adds presence's "at the desk".
    def current(self) -> dict | None: ...      # {"app", "project", "claude", "since", "window"}
    def stretch(self) -> tuple[str, float] | None: ...   # PR 5: (place, seconds), short detours kept
    def recent_opened(self, within_s: float = 600) -> list[tuple[float, str]]: ...  # PR 5
    def days_away(self, project: str, today: date | None = None) -> int | None: ...   # PR 5
    def subscribe(self, fn: Callable[[str, dict], None]) -> None: ...  # "switch" | "opened"
    def hint(self) -> str: ...
    def windows(self) -> list[dict]: ...       # open normal windows, private ones left out
    def active_output(self) -> str | None: ...
    def screens(self) -> list[dict]: ...       # [{"name", "x", "y", "w", "h", "scale"}]
```

---

### Task 1: KWin scripting and the D-Bus service (`kwin.py`, `kwin_scripts/`)

**Files:** Create `kwin.py`, `kwin_scripts/activity.js`, `kwin_scripts/close.js`, `kwin_scripts/raise.js`; Test `tests/test_kwin.py`

**Interfaces — Produces:**
- `SERVICE = "org.appy.Activity"`, `PATH = "/Activity"`, `ACTIVITY_SCRIPT = "appy-activity"`.
- `KWinScripts(connect=None)`: `load(path: Path, name: str) -> int` (unloads a leftover of that name first), `run(script_id: int)`, `unload(name) -> bool`, `run_once(js: str, name: str, wait_s: float = 1.0) -> None` (temp file, load, run, sleep, unload, delete).
- `ActivityService(handler: Callable[[dict], None], connect=None)`: `start() -> bool` (owns the name; False if taken), `stop()`. Each `Event(s)` call → `handler(json.loads(s))`, replies empty; bad JSON is dropped with a log line.
- `script_text(name: str, **values) -> str`: a `kwin_scripts/<name>.js` with `__KEY__` placeholders replaced by JSON values.
- JS events (`kind`): `hello` {windows, active, screens}, `activated` {window|null}, `caption` {window}, `added` {window}, `removed` {window}, `screens` {screens}, `output` {window}, `done` {action, found}. `window` = {id, cls, df, caption, pid, output, normal, closeable}.

- [ ] **Step 1: Failing tests:** the service's dispatch (`_handle(msg)`) with a fake connection: an `Event` method call with a JSON body calls the handler and sends a method return; a non-JSON body sends a return and doesn't call it; another member gets an error reply. `KWinScripts` with a fake `send_and_get_reply`: `load` calls `unloadScript` when `isScriptLoaded` is true, then `loadScript(s,s)`; `run(3)` targets `/Scripting/Script3` `org.kde.kwin.Script.run`. `script_text("close", IDS=["{a}"])` contains `["{a}"]` and no `__`. Each JS file passes `node --check` (skipped without node).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_kwin -v`: fails.
- [ ] **Step 3: Implement.** Service thread: `open_dbus_connection("SESSION")`, `RequestName(SERVICE, 4)` must reply 1, `receive(timeout=0.5)` loop.
- [ ] **Step 4: Run**: passes. Live once by hand: load `activity.js` against a throwaway listener, see `hello`, unload.
- [ ] **Step 5: Commit** `feat(screen): KWin scripts and Appy's activity D-Bus service`.

### Task 2: The activity model (`activity.py`)

**Files:** Create `activity.py`; Test `tests/test_activity.py`

**Interfaces — Consumes:** Task 1 event dicts. `tablet.notes.project_of(cwd)`.
**Produces:** the `Activity` interface above, plus `Activity(root: Path, *, entries: Callable[[str], str | None] = lambda df: None, private: str = "", counting=lambda: True, clock=time.time, procs: Callable[[], dict[int, tuple[int, str, str]]] | None = None, cwd_of: Callable[[int], str | None] | None = None)`, `.event(e: dict)`, `.tick()`, `.save()`, `friendly(cls, df) -> str`, `build(env, root=DATA/"activity", **kw) -> tuple[Activity, KWinScripts, ActivityService] | None`, `stop()`. `procs()` maps pid → (ppid, comm, first argv); `cwd_of(pid)` reads `/proc/<pid>/cwd`.

- [ ] **Step 1: Failing tests:**
  - `friendly("org.kde.konsole", "org.kde.konsole") == "the terminal"`, `"bambu-studio"` → `"Bambu Studio"`, an unknown with `entries` → its .desktop Name.
  - Activation of a konsole whose descendant `claude` has cwd `/x/appy` → `current()["claude"] is True`, project `appy`, `hint()` contains `Claude Code on appy`; after 40 min of clock `hint()` contains `40 min`.
  - A Firefox caption is never stored (`windows()` caption `""`); a caption with `Private Browsing` / `(Incognito)` and a `keepassxc` window → `current()` None, no time counted, not in `windows()`; `private="discord"` drops Discord.
  - Activation of a non-normal window (overlay) keeps the current app.
  - Time: konsole 10 min then Firefox 5 min, `tick()` → today's file has `the terminal` 600 s, `Firefox` 300 s, project `appy` 600 s; `counting` False adds nothing; a reload continues today's totals; the file before 05:00 is yesterday's.
  - `is_looking_at(pid=…)`: true for the claude pid under the active window, false under another window; `cwd` matches by realpath; two claudes in one konsole on different repos: the caption `RobotArmControl : claude — Konsole` decides.
  - `days_away("dummy")` from older files is 3; `stretch()` keeps its start over a 60 s detour; `subscribe` gets `"opened"` for `added` (not for `hello`).
- [ ] **Step 2: Run**: fails.
- [ ] **Step 3: Implement.** Claude: BFS over `procs()` from the window pid, comm `claude` (or argv[0] basename `claude`). Rescan the active window on activation and on `tick()`. Browsers, password managers and private markers as module constants.
- [ ] **Step 4: Run**: passes.
- [ ] **Step 5: Commit** `feat(screen): the activity watcher (current app, Claude Code, today's time)`.

### Task 3: Looking (`look.py`)

**Files:** Create `look.py`, `dev/check_look.py`; Test `tests/test_look.py`

**Interfaces — Consumes:** `Activity.active_output()`, `.screens()`, `.current()`; `ShownStore.add_image`.
**Produces:** `Look(client, model, root=DATA/"looks", activity=None, store=None, capture=None, clock=time.time)`, `.look(at: str = "screen") -> str` (the tool's JSON), `crop_output(img, screens, name) -> ndarray`, `kscreen_screens(text: str) -> list[dict]`, `describe(client, model, jpeg: bytes, what: str, app: str | None) -> str`, `LookError`. `KEEP = 20`, `MAX_TOKENS = 250`, `TIMEOUT_S = 20`, `MAX_WORDS = 120`.

- [ ] **Step 1: Failing tests:**
  - `crop_output` of a 6912×2160 image with the measured screens: `HDMI-A-3` → 1920×1080 taken from x ≥ 3072; `eDP-1` → 1920×1080 from y 432.
  - `kscreen_screens` of a captured `kscreen-doctor -o` text (ANSI codes included) gives both outputs with geometry and scale.
  - `look("screen")` with a fake capture and a fake client: the request has an `image_url` data URL, `reasoning_effort="none"`, `max_tokens=250`, `timeout=20`; the history-facing result JSON has `description`, `looked_at`; a 300-word reply is cut to ≤ 120 words at a sentence end; a file lands in `root`; 25 looks keep 20 files; the store gets `add_image("look", path, caption=…, show=False)`.
  - The prompt names Appy's mascot and chat bubbles.
  - `window` captures with `-a`; without activity, `screen` uses `-m`; an unknown `at` is an error; a failing capture or model returns `{"error": …}` without raising.
- [ ] **Step 2: Run**: fails.
- [ ] **Step 3: Implement.** JPEG q92 for the model and on disk.
- [ ] **Step 4: Run**: passes. `dev/check_look.py` (live: screenshot → Gemma, prints timings and the description; `--at window|screens`).
- [ ] **Step 5: Commit** `feat(screen): look at the screen, a side call to Gemma with the screenshot`.

### Task 4: Apps (`apps.py`)

**Files:** Create `apps.py`; Test `tests/test_apps.py`

**Interfaces — Consumes:** `Activity.windows()`, `.current()`; `KWinScripts.run_once`; `script_text`.
**Produces:** `parse_desktop(text, app_id) -> dict | None` ({id, name, generic, keywords} from `[Desktop Entry]` only; None for NoDisplay/Hidden/non-Application), `AppIndex(dirs=DESKTOP_DIRS)` with `.find(name) -> tuple[dict | None, float, list[str]]` (best, score, close names), `Apps(index, activity=None, kwin=None, launch=None, own_pids=None)`, `.run(action, name="") -> str`, `.confident(name) -> bool` (Name/alias/id match, for the forced route), `.is_open(name) -> bool`. `ALIASES` (incl. `"the slicer"`/`"slicer"` → `com.bambulab.BambuStudio`), `OVERLAY_CLASSES = {"dev.appy.overlay", "appy-ui"}`.

- [ ] **Step 1: Failing tests:**
  - `parse_desktop` ignores `[Desktop Action …]` Names and `Name[de]`.
  - `find`: "the slicer", "bambu studio", "bamboo studio" → BambuStudio; "terminal" → Konsole; "web browser" → Firefox; "zzz" → None with up to two close names.
  - `run("open", "bambu studio")` launches `com.bambulab.BambuStudio`; when a window of it is open, runs the raise script instead.
  - close: one window → `close.js` with its id; several with the active one among them → the active; several, none active → `{"which": [captions]}` and nothing closed; a caption snippet picks one; Appy's own terminal (pid in `own_pids`) and the overlay refused; nothing open → error.
  - `list` names apps with window counts, the front one first; without activity, `close`/`list` say the watcher is off.
- [ ] **Step 2: Run**: fails.
- [ ] **Step 3: Implement.** `own_pids` default: Appy's pid ancestry plus its parent's other children whose class is an overlay class.
- [ ] **Step 4: Run**: passes.
- [ ] **Step 5: Commit** `feat(screen): open, close and list apps`.

### Task 5: Tools, forced routes and the agent

**Files:** Modify `tools.py`, `agent.py`; Test `tests/test_screen_tools.py`, `tests/test_agent.py`

**Interfaces — Produces:** `tools.LOOK_TOOL_SCHEMAS`, `tools.APPS_TOOL_SCHEMAS`, `set_look(look)`, `set_apps(apps)`, `look(at="screen")`, `apps(action="", name="")`, `look_call(text, recent_tools) -> ForcedCall | None`, `apps_call(text) -> ForcedCall | None` (both inside `forced_call`, after the desk); `agent.prune_old_tool_outputs(messages, keep_recent, keep_latest=frozenset())` and `Agent(..., keep_latest_tools=frozenset())`.

- [ ] **Step 1: Failing tests:**
  - look route → `ForcedCall("look", {"at": …})`: "look at this", "Appy, take a look", "check this out", "what do you think of this?", "what's on my screen", "look at this window" (window), "look at both screens" (screens), "look again" after a look. Not: "I'm looking at this bug", "don't look", "check this song out", "what do you think of this song", "what do you think of this?" while music plays, anything when `_look` is None.
  - apps route: "open the slicer" / "launch firefox" → open with the name; "close bambu studio" only when it's open; "what apps are open?" → list; "open dummy" stays the desk's when Dummy is a project; "close it" stays the desk's; "start a timer" isn't forced.
  - `prune_old_tool_outputs` with `keep_latest={"look"}` keeps the newest look result and blanks an older one.
  - Schemas: each under 400 characters of JSON.
- [ ] **Step 2: Run**: fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite: passes.
- [ ] **Step 5: Commit** `feat(screen): the look and apps tools and their forced routes`.

### Task 6: Wiring, docs, what's new

**Files:** Modify `main.py`, `README.md`, `CLAUDE.md`, `docs/whats-new-4.5.md`, `.gitignore` if needed; Test `tests/test_screen_wiring.py`

- [ ] **Step 1: Failing tests:** `activity.build(env={"APPY_ACTIVITY": "0"})` is None; `look.build(…, env={"APPY_LOOK": "0"})` is None; the hint joins into a turn's hint (`address.join`).
- [ ] **Step 2: Implement** in `main.py`: build activity (start the service, then load and run the script; unload and stop in `finally`), `Look` (with `tablet.store` when the tablet is on), `Apps`; schemas into the agent; `keep_latest_tools={"look"}`; `activity.hint()` in the hint of Tudor's turns.
- [ ] **Step 3:** README "Screen sight" section (what, env vars `APPY_LOOK`, `APPY_ACTIVITY`, `APPY_ACTIVITY_PRIVATE`, data files, privacy, the KWin script), CLAUDE.md line, what's new under "PR 2".
- [ ] **Step 4: Run** both full suites.
- [ ] **Step 5: Commit** `feat(screen): wire screen sight into the brain; docs`.

## Review Focus

- Appy killed without cleanup leaves `appy-activity` loaded: the next start must unload it before loading (Task 1 test on `load`).
- Two Appys (the second overlay setup) on one desktop: the second can't own `org.appy.Activity`; it must run on without a watcher, not crash (Task 1: `start()` False).
- A window event arriving before `hello` (or `hello` lost): `event()` must work with an unknown window (Task 2: activation first).
- Spectacle missing or failing (Wayland session gone): `look` returns an error JSON (Task 3).
- "Close the terminal" with Appy running in one of five konsoles, the active one his own: asks which among the other four, never his (Task 4).

## As built (notes for review)

- `activity.build()` returns the `Activity` (not a tuple); `Activity.start(scripts=None,
  service=None) -> bool` owns the D-Bus name, loads and runs the KWin script and starts the 30 s
  ticker; `stop()` unloads it. A taken name (a second Appy) or KWin failing leaves
  `watching == False` and Appy runs on: no hint, `apps` can only open, `look("screen")` uses the
  mouse's monitor.
- Extra reading API on `Activity` beyond the interface block: `place()`, `recent_switches()`,
  `today()` (today's totals dict), `wait_done(action, timeout)` / `forget_done()` (the one-shot
  scripts' `done` event), `is_private(window)`, `watching`.
- Messengers and mail (Discord, ZapZap/WhatsApp, Telegram, Signal, Slack, Thunderbird, KMail…)
  have their titles dropped like browsers: chat titles name people.
- The watcher sends caption changes for the active window only (enough for the hint and the
  current app; the open-window list refreshes a caption when that window is activated).
- `look` asks for at most 80 words (≤ 120 enforced in code): live on 12 Dec the Mac generated
  ~16 tokens/s (first token 3.4 s), so a ~90-word description took 9–12 s in all; shorter is
  faster. The screenshot is sent as JPEG q92.
- `Apps.watching` (property) and `AppIndex.confident(name)` feed the forced route; the route
  calls `_apps.index.confident`, `_apps.is_open`.
- `tests/test_screen_wiring.py` checks `main()`'s wiring in its source, like the tablet's.
- Verified live, read-only: the watcher's hello (screens, 11 windows, the active one), the hint
  (`Claude Code on fifi`), `apps list`, the close and raise scripts against a window id that
  doesn't exist (`found: 0`, nothing closed), every script unloaded afterwards; a real
  screenshot → Gemma round trip (`dev/check_look.py`). Not verified live: opening or closing a
  real app (not allowed while Tudor's away), `kstart --application` launching.

### Review fixes

Merged `feat/vision-tablet` (its 9 review-fix commits) first, cleanly. Then, one commit each:

1. **Close by app, not by title.** `Apps._close` matches the app's identity first (`_window_score`:
   the friendly name, an alias, the desktop id or WM class; windows known only by WM class, like
   `bambu-studio`, now find their `.desktop` entry). A caption only narrows among that app's
   windows, or picks a window from the last `which` answer (kept in `Apps._which` until the next
   close), or is a window's whole title. So "close dummy" doesn't close the terminal titled
   "dummy : claude", "close code" doesn't close Dolphin in ~/code, "close slicer" doesn't close
   Kate on "slicer notes.md", and refuse-self no longer refuses when Dummy's own window is open.
2. **Only a whole name is acted on.** In strong mode (`AppIndex.confident`, the forced route) a
   word of a name (subset/prefix) no longer counts; in normal mode it scores `PART` (0.8), under
   `CONFIDENT`. Desktop ids and id tails that are plain words (`app`, `desktop`, `info`, …:
   `GENERIC_TAILS`) don't count either. The forced close needs `is_open(name, strong=True)`.
   The tool itself answers `{"did_you_mean": ...}` without opening or closing for a match under
   `CONFIDENT` (a part of a name, a generic name or a keyword), so the model asks first.
   Checked on the real index: no single common word (`words.py` list) is forced any more except
   real names and aliases (files, settings, browser, terminal, console, discover, calculator);
   "open code" is no longer forced ("open vs code" is).
3. **"look at it later" takes no screenshot.** `_LOOK_ASK` ends with `_SCREEN_END`, or a new
   clause after punctuation ("look at this, the build failed again"); a thing after this/that is
   allowed ("look at this error"). `_LOOK_LATER` rejects time/deferral words and the weather
   outside (snow, rain, outside, the sky). "can you see this/that?" is now forced too (it wasn't).
4. **Look follow-ups only right after a look.** `tools.run_tool` records the tools each turn
   calls (`_turn["tools"]`), `new_turn` moves them to `_turn["tools_before"]`; a follow-up needs
   the turn before to have ended with `look`, and the bare ones ("again", "try again", "now",
   "and now?") need that turn to have been only the look. `look_call`'s `recent_tools` argument
   is kept (signature) but no longer used for this.
5. **The look's side call doesn't retry:** `client.with_options(max_retries=0,
   timeout=TIMEOUT_S)`; tested against a local socket that never answers (one connection,
   back in ~TIMEOUT_S).
6. **A closed or left window stops being current.** `removed` of the current window,
   `activated(null)` and an activation of the bare desktop (the KWin script now sends
   `desktop: !!w.desktopWindow`) count its time and clear it; the overlay, panels and popups are
   still ignored. Back within `STRETCH_GRACE_S` the stretch goes on, and the switch across a
   moment of nothing still counts (`Activity._gone`).
7. **The KWin script can't outlive Appy.** `activity.start()` runs inside the main loop's `try`;
   `activity.stop()` is second in its `finally` (after `ducker.close()`, before the player's
   up-to-3 s stop; guarded); `start()` unloads the script when `run()` fails after `load()`.
   `tests/test_misc.py`'s shutdown-order test now checks the player stops before the slow parts
   instead of being exactly the second line.
