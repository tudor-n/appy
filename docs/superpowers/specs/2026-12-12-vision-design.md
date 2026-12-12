# Appy 4.5: vision (design and feasibility)

Brainstormed with Tudor on 2026-12-12. **Tudor** marks what he said or decided; everything else is
**my call** and can be corrected. The "Measured" numbers come from probes run the same day against
the real machines (scripts in the session scratchpad, not kept).

## Why

Tudor wants Appy to feel more alive and involved, not to become a work tool: *"just so I can show
him something, like 'look at this' … basic conversationalism. I have Claude for any actual work
and image processing"* (**Tudor**). 4.5 gives Appy eyes on the laptop screen, lets him write down
what's on the whiteboard, and gives him a screen of his own: the Samsung tablet on the workbench,
which ATLAS used to own.

## Goals

Four pieces. The tablet comes first (agreed): the others send things to it.

1. **The tablet is Appy's screen (Tudor).** Appy takes over the workbench tablet from ATLAS. He
   can send things to it to look at (a screenshot, a whiteboard capture, a diagram, text) when
   asked. Tudor can type notes on it and get them on the laptop to copy and paste anywhere.
2. **Screen sight (Tudor).**
   - "Look at this": Appy looks at the screen when asked and talks about it.
   - He knows what Tudor is doing (Claude Code in the terminal, tinkering in an app) and
     **sometimes brings it up himself** (Tudor), on top of 4.4's openers.
   - He opens and closes apps when asked (Tudor).
3. **Claude Code sessions and usage (Tudor, added the same day).** Appy says when a Claude Code
   session needs Tudor or has finished, as ATLAS did. He also shows the plan usage (5-hour and
   weekly) on a card when asked, and says so with the card when it runs hot.
4. **Whiteboard capture (Tudor).** Tudor turns Dummy's camera to the whiteboard by hand (MVP;
   motorising is for later, **Tudor**). Appy reads the board into notes, turns diagrams into
   something usable, files the result on the desk and shows it on the tablet.

## Non-goals

- Real work on images: code review from a screenshot, detailed analysis. That's Claude's job
  (**Tudor**).
- Watching the screen's pixels continuously. "Knowing what he's doing" comes from window
  information, not screenshots (my call; see Feasibility).
- A motorised camera mount (**Tudor**: later).
- Reading handwritten paper pages (the 3 Dec page-reader idea). It shares the reading path and can
  come later on top of piece 4.
- Bringing ATLAS's TODAY tab and full AGENTS list to the tablet. Possible later; not part of 4.5
  (my call). ATLAS's measurement requests, its "session needs you / finished" lines and its usage
  meter *are* carried over (**Tudor**): requests in piece 1, the rest in piece 3.
- Clicking, typing or driving apps beyond open and close.

## Anti-goals (a failure even if it works)

- **Creepy:** Appy taking screenshots nobody asked for, or saying what's in a browser tab title
  (my call).
- **Narrating:** a remark on every window switch. Screen remarks are rare and go through 4.4's
  spacing and backing off.
- **Making things up:** saying the board or the screen shows something it doesn't. Anything
  unreadable is said to be unreadable.
- **Losing work:** closing an app in a way that skips its "save changes?" prompt.
- **A second owner for notes:** ATLAS and Appy both holding Tudor's notes (reason for approach A).

## Constraints

- **The model:** Gemma 4 26B-A4B in LM Studio on the Mac mini, loaded as a vision model (`vlm`),
  24,576-token context (`compaction.CONTEXT_TOKENS`). The system prompt stays fixed after
  startup (KV cache); anything new reaches the model as a turn, a tool result or a hint.
- **The startup context budget** (~2.9k tokens, mostly tool schemas, per the 4.4 design). Add as
  few tools as possible.
- **The laptop GPU** (RTX 5050, 8 GB) is already shared by Whisper turbo, Kokoro and the presence
  models. There's no room for a local vision model, so all vision goes to the Mac.
- **The tablet:** Samsung SM-T110, Android 4.2 stock browser, 1024×600. Plain ES5 only: no
  `fetch`, no WebSocket, no modules (ATLAS hit all of these). Long-polling over XHR works.
- **The desktop:** KDE Plasma 6.6 on Wayland, two monitors (eDP-1 1920×1080 at 1.25 scale,
  HDMI-A-3 1920×1080).
- **Self-started screen remarks** depend on 4.4 PR 3 (openers and event lines) being merged.
  Nothing else in 4.5 depends on 4.4.
- Fixes go in code, not prompt wording (QA 9 Dec lesson, as in 4.4).

---

## Feasibility: what the hardware and software can do

| Question | Answer | How we know |
|---|---|---|
| Can the model see? | Yes. LM Studio lists `gemma` as `vlm`. | `/api/v0/models`, 12 Dec |
| How fast is "look at this"? | Measured: a 1920×1080 screenshot with `reasoning_effort: none` gives the first token in 2.0–2.6 s and a two-sentence reaction in ~3.1 s. Text alone: first token in 0.19 s. | probe, 12 Dec |
| Full resolution or downscaled? | At 1920 px it picked out a specific detail ("full suite green"); at 1024 px only "lots of test output". Send full resolution. | probe |
| What does an image cost in context? | **Unknown.** LM Studio reports an image as ~1 prompt token. The extra ~1.8 s of prefill suggests a few hundred tokens. The design keeps images out of the chat history, so the chat context doesn't depend on it. | probe |
| Reasoning on or off for vision? | Off. Whiteboard JSON with `none`: 6.4 s, 143 tokens. With `low`: 57 s, 1,351 tokens, the same text. | probe |
| Can it read a whiteboard? | On a synthetic board (script font, three marker colours, perspective, a glare patch): every line read, one O/0 slip ("BNO085" → "BN0085"), the box-and-arrow diagram turned into correct Mermaid. **Real handwriting is untested** (test T1 below). | probe |
| Screenshot on Wayland without prompts? | Yes. `spectacle -b -n -m` (monitor under the mouse): 0.50 s. `-a` (active window): 0.42 s. `-f` (all screens) is the same tool. KWin's `ScreenShot2` D-Bus interface needs a desktop-file authorisation; Spectacle doesn't. | probe |
| Know the active app and window title? | Yes, without prompts. A KWin script loaded through `org.kde.kwin.Scripting` read `org.kde.konsole` and its caption. | probe |
| Push window changes to Appy? | Yes. A KWin script can `callDBus()` a service Appy owns. `jeepney` (pure-Python D-Bus) is already in the venv, used by Riff for MPRIS. | probe + `requirements.txt` |
| Open apps? | Yes. `gtk-launch`, `kstart` and `kioclient exec` are installed; 261 `.desktop` entries to match against. | probe |
| Close apps safely? | Yes. A KWin script's `window.closeWindow()` is the same as clicking ✕, so the app's own save prompt still shows. | KWin scripting API |
| Put text on the laptop clipboard? | Yes, through Klipper's D-Bus `setClipboardContents`. `wl-copy` isn't installed. | probe |
| Whiteboard camera? | Dummy's workbench camera (Microdia "Vitade AF", autofocus), calibrated at 1920×1080 MJPG. Dummy recalibrates by itself after the camera moves, so turning it is a non-issue (**Tudor**). | `RobotArmControl/vision.py`, Tudor |
| Can Appy get a whiteboard-quality frame today? | **No.** While Dummy's server runs (it was running during the probes), `/frame.jpg` returns only the *display* copy: downscaled (`DISP_W` 960; the probe got 640×360) with the grid and marker overlays drawn on it (`vision._publish`). **Dummy's server needs a clean full-resolution still endpoint** (a change in `RobotArmControl`). | probe + code |
| Is 1080p enough for a whiteboard? | By estimate, yes. A 1.2–1.5 m board filling 1920 px is ~1.3–1.6 px/mm, so a 4 cm marker letter is ~50–65 px tall. The 3 Dec note rejected this camera for *paper*, where letters are 3–4 mm. | estimate (T1 checks it) |
| Diagrams to images on the laptop? | Node 24 and Google Chrome are installed, so `@mermaid-js/mermaid-cli` (`mmdc`) can render with the system Chrome. Graphviz `dot` is installed as a fallback. | probe |
| Tablet reachable? | The laptop is `192.168.0.200` on the LAN. ATLAS's tablet page, pairing and LAN guard already work against this tablet. | `ip addr`, ATLAS code |

### Tests still to run before or during building

- **T1, whiteboard (needs Tudor, ~10 min).** Write a real board: a list, a to-do or two, a box
  diagram, two colours. Turn Dummy's camera at it, take a full-resolution still, and run the
  piece 4 prompt. **Pass:** reviewing the result takes less effort than typing it. If it fails,
  options are moving the camera closer, an LED-strip white light during the capture (Appy drives
  the strip), or a second pass at `reasoning_effort: low` on just the parts listed as unreadable.
  Until the still endpoint exists, stop Dummy's server and grab the frame with OpenCV directly.
- **T2, tablet (trivial).** The SM-T110 loads a page from Appy's new port and long-polls.
- **T3, image cost (optional).** Only matters if images ever enter the chat history (they don't
  in this design).

---

## Approaches: where the tablet's page lives

- **A. Inside Appy's brain. Picked by Tudor.** `main.py` runs a small LAN web server for the
  tablet. ATLAS's tablet code (pairing, LAN guard, long-poll, in-page keyboard, DUMMY tile) is
  ported and kept ES5. Everything Appy sends, and every note typed, goes in-process. Cost: with
  Appy stopped, the tablet shows only "can't reach Appy" (the DUMMY tile still works; see below).
- B. Revive ATLAS as the tablet's server and have Appy push to it. Rejected: a second stack running
  all the time for one screen, and two owners of Tudor's notes. Appy already replaced ATLAS's role
  ("no need" to import from it, 3 Dec desk design).
- C. Dummy's arm server hosts the home screen. Rejected: it only runs while Dummy is in use, and it
  ties Appy's screen to the arm's repo.

Also decided by the hardware, not a choice: all vision goes to Gemma on the Mac; screen activity
comes from a KWin script.

---

## Piece 1: the tablet as Appy's screen

**Server (my call).** A new package `tablet/` in the brain, served on the LAN at port **8003**
(8001 is the overlay's WebSocket, 8002 the pill bridge), started by `main.py`. Ported from ATLAS
(`/mnt/data/ATLAS/app/atlas/tablet*.py`, `app/web/tablet/`):
- **Pairing:** a 6-digit code shown in Appy's overlay and spoken on request ("pair the tablet"),
  then a long-lived cookie. ATLAS's flow and screen are reused.
- **LAN guard:** only `/tablet/*` and `/api/tablet/*` answer to non-loopback clients. Everything
  else stays loopback-only.
- **Long-poll** `GET /api/tablet/wait?since=<version>` and `GET /api/tablet/state`, as ATLAS.
- The page stays ES5, keeps text as text nodes (ATLAS rule 6), and keeps ATLAS's keyboard
  (`kb.js`) and storage backup for half-typed text.

**Screens.**

```
HOME                                        APPY
┌──────────────────────────────────┐        ┌──────────────────────────────────────┐
│                           13:35  │        │ ‹ HOME     SHOWN · NOTES       13:35 │
│ ┌─────────────┐ ┌─────────────┐  │        │ ┌──────────────────────────────────┐ │
│ │   DUMMY     │ │   APPY      │  │        │ │  the screenshot / whiteboard /   │ │
│ │ 6-DOF ARM   │ │  ● idle     │  │        │ │  diagram / text Appy sent        │ │
│ ├─────────────┤ ├─────────────┤  │        │ │        (pinch to zoom)           │ │
│ │ ● arm online│ │ 1 new thing │  │        │ └──────────────────────────────────┘ │
│ └─────────────┘ └─────────────┘  │        │  ◂ older            whiteboard · 13:20 │
└──────────────────────────────────┘        └──────────────────────────────────────┘
```

- **HOME:** the DUMMY tile (opens the arm UI at `http://192.168.0.200:8080`, status from Dummy's
  server, as ATLAS's tile did) and an APPY tile (his state, and "N new" when something was sent).
  Dummy's arm UI already takes its `‹ HOME` return address from a `?home=<url ending in /tablet>`
  query parameter, and an address with a port passes its check. So the DUMMY tile opens the arm UI
  with `?home=` set to Appy's tablet page, with no change in `RobotArmControl`.
- **SHOWN tab:** the newest item full screen; older ones a tap or swipe back; the last **20** kept
  (my call). Kinds: `image` (screenshot, whiteboard photo, rendered diagram) and `text`
  (Markdown rendered to plain HTML on the laptop, since the tablet can't run a Markdown library).
  Images are resized to at most 2048 px wide, JPEG q85, which keeps pinch-zoom useful without
  overloading a 2013 tablet (my call; the builder checks memory on the real tablet).
- **When something new arrives:** if the tablet is on HOME or APPY, it jumps to SHOWN. If it's in
  Dummy's arm UI (a different page), it doesn't. The APPY tile shows "new" when Tudor comes back.
  Appy says one line: "It's on the tablet."
- **Without Appy running:** the page is cached by the tablet's browser. It shows "can't reach
  Appy", and the DUMMY tile links straight to the arm UI so the arm is never locked out (my call).

**Notes: typed on the tablet → copyable on the laptop (Tudor).**
- The NOTES tab: a text box with ATLAS's keyboard, SEND, and the list of past notes (delete only,
  no editing; my call).
- A sent note is saved to `~/.local/share/appy/tablet-notes.jsonl` and sent to the overlay as a
  new `note` message (PROTOCOL.md). It shows in the chat as a "from the tablet" bubble. **Clicking
  it copies it** (GTK clipboard, in `appy-ui`).
- "Copy that" / "copy my last note" by voice puts it on the clipboard through Klipper. This is code
  on a forced route (the `tools.forced_call` pattern), not a model decision (my call).
- **Appy knows the note (my call):** the note goes into the history as a hint on Tudor's next turn
  ("Tudor typed on the tablet at 14:02: …"), so "what did I just write?" works. It isn't a turn
  of its own, and Appy doesn't react out loud to every note.
- Notes stay a scratchpad. "File that" uses the existing desk tools.

**Sending to the tablet.** One new tool, `show_on_tablet(what, text?)`, where `what` is
`last_look` (the last screenshot), `last_whiteboard`, or `text`.
- **Only when asked (my call):** a "look" does **not** send its screenshot to the tablet unless
  Tudor asks ("put it on the tablet"). Only the whiteboard flow sends on its own, because showing
  the result is part of that request.
- **Diagrams Appy makes up (my call; Tudor asked for "a diagram, or anything"):** `text` may
  contain fenced Mermaid blocks. The laptop renders them to PNG for the tablet, so "draw that on
  the tablet" works. The Mermaid renderer (`mmdc`, validation, one retry) is built in **PR 1**,
  and the whiteboard reuses it.

**Measurement requests from Claude Code agents (Tudor: carried over from ATLAS).** ATLAS let an
agent post a checklist of measurements to the tablet (`atlas-request "<title>" "<item>" …`, e.g.
"ArUco ID 3 to arm base"), and Tudor answered at the bench. Appy takes this over:
- **Posting:** `bin/appy-request "<title>" "<item>" […]`, standard library only (ATLAS's
  `request_client.py` is the model). It POSTs to Appy's loopback-only `/api/requests` with the
  agent's working directory. It says plainly whether it was sent and exits non-zero if Appy isn't
  running.
- **Keeping old instructions working (my call):** the existing `~/.local/bin/atlas-request`
  wrapper is rewritten to call `appy-request`, so anything that already knows the old name still
  works.
- **On the tablet:** a request shows at the top of NOTES as a checklist: one field per item, typed
  with the keyboard, then SEND. Items can be skipped. It's ported from ATLAS's request screen.
- **Appy says so (my call):** when a request arrives, Appy says one line: "Claude's asking for a
  couple of measurements on the tablet." It's a self-started line, dropped if stale like the
  others, and said only while Tudor is in the room. It's not said in focus mode; the tablet still
  shows the request.
- **Answers:**
  - They land as a tablet note: the request's title, then `- item: answer` lines and a
    "not answered" line, as ATLAS's `answer_text` did. That makes them a copyable bubble on the
    laptop, ready to paste back into the agent.
  - **New (my call):** `appy-request --wait` blocks until Tudor answers (at most 9 min, under
    Claude Code's 10 min Bash limit) and prints the answers. The agent gets them directly instead
    of Tudor pasting them. Without `--wait` it returns at once, as ATLAS's did.

**Retiring ATLAS's tablet side (part of PR 1, my call).** So two servers never claim the tablet:
- turn off ATLAS's `tablet_lan` setting;
- point the tablet's browser start page at Appy (`http://192.168.0.200:8003/tablet`).

ATLAS's Claude Code hooks and status line in `~/.claude/settings.json` (port 8090) are
**switched to Appy's** in piece 3 (see there), only with Tudor's OK at the time and with a backup
of the file. ATLAS itself (`/mnt/data/ATLAS`) is left as it is.

## Piece 2: screen sight

### 2a. "Look at this"

- **Trigger:** a new tool `look(at)` with `at` = `screen` (default: the monitor the active window
  is on), `screens` (both), or `window` (the active window only). A forced route catches the
  obvious phrasings ("look at this", "what do you think of this", "check out my screen") the way
  weather is forced today, because Gemma skips tools for follow-ups (agent.py's 12 Dec
  measurements).
- **Capture:** Spectacle in the background (`-b -n`), full resolution. "The active window's
  monitor" comes from the activity watcher (2b), which knows each window's output. Capture all
  screens with `-f` and crop to that output's geometry (scale 1.25 on eDP-1), since `-m` follows
  the mouse instead.
- **Seeing:** a **side call** to Gemma with the image (not in the chat history): reasoning off, a
  bounded `max_tokens` (~250), a timeout (~20 s), the `taste/llm.py` patterns. It asks for a
  plain, factual description: what app or page, the visible text that matters, anything notable.
  It's told the small mascot and chat bubbles are Appy himself.
- **Talking:** the description comes back as the tool result. Appy's normal turn reacts to it in
  his own voice. Total time ≈ 3 s capture and description, plus the turn. The existing filler
  line before a tool runs covers the wait.
- **History:** only the description (≤ ~120 words) stays, so follow-ups ("what was the error
  again?") work. The image never enters the chat context.
- **Kept on disk:** the last screenshot in `~/.local/share/appy/looks/` (last 20), so
  `show_on_tablet("last_look")` can send it.
- **Off:** `APPY_LOOK=0`.

### 2b. Knowing what Tudor is doing

- **Watcher (my call):** a KWin script (`appy-activity`), loaded by `main.py` at startup through
  `org.kde.kwin.Scripting.loadScript` and unloaded at exit. On `workspace.windowActivated` and
  caption changes it calls a D-Bus service Appy owns (`org.appy.Activity`, served with `jeepney`)
  with the window's resource class, caption, pid and output name.
- **`activity.py`** keeps the current app, since when, today's time per app and project, and the
  last few switches. It saves daily totals to `~/.local/share/appy/activity/<date>.json` for
  "back to a project after days away".
- **Friendly names:** a small map from resource class to name (`org.kde.konsole` → "the
  terminal", `code` → "VS Code", `bambu-studio` → "Bambu Studio", …).
- **Claude Code:** found from the process tree. A `claude` process under the terminal's pid, and
  its working directory (`/proc/<pid>/cwd`) gives the project ("Claude Code on appy"). It doesn't
  rely on window captions.
- **Privacy (my call):**
  - Browsers are recorded by app name only; their titles (tab titles) are dropped.
  - Password managers and private browser windows are dropped entirely.
  - An ignore list lives in `.env` (`APPY_ACTIVITY_PRIVATE`).
  - Nothing here takes a screenshot.
- **Context hint:** each of Tudor's turns gets one short line, e.g. `now: Claude Code on appy,
  40 min`. It's a hint, not a prompt edit, so the KV cache is untouched. Appy uses it when
  relevant ("still on the overlay?") and is told not to recite it.
- **Off:** `APPY_ACTIVITY=0`.

### 2c. Bringing it up himself, sometimes (Tudor)

Builds on 4.4 PR 3 and ships after it. Screen activity becomes:
- **Event lines (my picks):**
  - a long stretch in one app or project (≥ 90 min);
  - opening a notable app (Bambu Studio, which can tie into printer status; KiCad; Dummy's app);
  - coming back to a project after ≥ 3 days away.
- **An opener kind `screen`:** one real fact about what he's doing, in 4.4's rotation.
- **Rules:**
  - Only while presence has Tudor **at the desk**, so the cameras and the window agree.
  - Banter mode only, like 4.4.
  - Same spacing, never the same kind twice, cooldowns, and going quiet after two ignored lines.
  - Never every window switch, and never anything from a browser title.

### 2d. Opening and closing apps (Tudor)

- **One new tool, `apps(action, name)`,** with `action` = `open | close | list`.
- **Open:** fuzzy-match `name` against the `.desktop` index (Name, GenericName, Keywords, plus a
  small alias map such as "the slicer" → Bambu Studio), then launch it with `gtk-launch <id>`.
  No good match: Appy says so and names the closest one or two.
- **Close:**
  - A KWin script function closes the matching windows gracefully (`closeWindow()`).
  - Several windows of that app: the active one if it's one of them, otherwise Appy asks which.
  - Never force-kill (my call).
  - It refuses to close the terminal running Appy itself (pid ancestry) and Appy's overlay.
- **List:** "what's open?" from the activity watcher.

## Piece 3: Claude Code sessions and usage

### 3a. Hearing from Claude Code

- **The hooks.** `~/.claude/settings.json` has ATLAS's hooks on `SessionStart`,
  `UserPromptSubmit`, `PostToolUse`, `Notification`, `Stop`, `StopFailure` and `SessionEnd`, and
  a `statusLine` command, all sending to port 8090 (nothing listens there now).
- **Appy's script:** Appy ships `bin/appy-hook` (standard library only, run with `python -I -S`,
  modelled on ATLAS's `hook_client.py`), with two modes:
  - `event` posts the hook's JSON to Appy's loopback-only `/api/claude/event`;
  - `statusline` posts the status line JSON's `rate_limits` to `/api/claude/usage` and prints a
    plain status line.
- **Never slows Claude down:** ~1 s timeout, always exits 0, says nothing when Appy is down.
- **Switching over:** the settings entries are switched from ATLAS's client to `appy-hook`, **only
  with Tudor's OK at the time**, after backing up the file. No other key in that file changes.
  ~~`PostToolUse` is dropped (my call): it fires on every tool call and Appy doesn't need it.~~
  Re-added (async) in PR 3's review fixes: without it Appy couldn't tell a waiting session was
  answered (the transcript's time guessed wrong both ways); Appy keeps it in memory only.
- **Session tracker** (`claude_sessions.py`, after ATLAS's `agents.py`): one row per
  `session_id`, holding:
  - the working directory, the project (the worktree's repo name) and the branch;
  - the state: `running` from a prompt, `waiting` from a `Notification` of `permission_prompt`,
    `elicitation_dialog` or `agent_needs_input`, `finished` from `Stop`, `failed` from
    `StopFailure`, gone at `SessionEnd`;
  - when the current turn started.
- **Untrusted text:** payload fields (cwd, message) come from outside. They're never put into a
  prompt as instructions; Appy is only handed the project, the branch and the state.

### 3b. What Appy says (Tudor: option A)

- **"Needs you"** (permission prompt, a question, a failure): always said, in focus mode too, as
  one short line naming the project or branch ("Claude on appy-44 needs your permission, sir").
  Still waiting after ~10 min: said once more, never a third time (my call).
- **"Finished": only when Tudor isn't looking at that session and the turn ran over ~1 min
  (Tudor picked A).**
  - "Looking at it" means the active window (2b) is the terminal or editor that session runs in,
    found by the `claude` process's pid ancestry and its working directory, and presence has him
    at the desk.
  - Short turns and sessions he's watching say nothing.
- **Merging:** lines arriving within a few seconds become one ("two sessions finished: appy-44
  and Dummy"), as ATLAS's `MERGE_S`. Tudor runs many worktrees at once.
- **While he's out of the room:** lines wait and come as one when he's back ("While you were out,
  the proactivity session finished and Dummy's is waiting on you").
- **Self-started turns:** "needs you" is never dropped as stale, like timed reminders. "Finished"
  follows the normal stale rule, apart from the while-you-were-out summary.
- **Tablet:** the APPY tile shows "1 Claude waiting".
- **Off:** `APPY_CLAUDE_WATCH=0`.

### 3c. The usage card (Tudor)

- **Where the numbers come from:** Claude Code's status line JSON carries
  `rate_limits.five_hour` and `rate_limits.seven_day`, each with `used_percentage` and
  `resets_at`. ATLAS's `usage.py` stored exactly this, and its rules carry over:
  - a newer window replaces an older one;
  - a window whose `resets_at` has passed shows as reset.
- **Freshness:** the numbers refresh only while a Claude Code session is open. The card shows
  how old they are when that's more than ~10 min.
- **The card:** a new overlay widget kind, `usage`, with two bars, each with its percentage and
  reset time:

  ```
  ┌ Claude usage ──────────────────┐
  │ 5 hours  ████████████░░░  81%  │
  │          resets 16:40          │
  │ week     ██████░░░░░░░░░  43%  │
  │          resets Mon 09:00      │
  └──────────── updated 2 min ago ─┘
  ```

- **Asked for:** "show my usage" / "how's my Claude usage?" brings the card up and **it stays**,
  with no fade-out, like the desk card. "Put it away" (or a click) closes it.
  - A forced route catches the phrasings (the `forced_call` pattern), and Appy answers in one line
    as he brings it up.
  - One new tool, `usage_card(show: bool)`, or a forced route alone if the tool budget is tight
    (builder).
- **Running hot (Tudor):**
  - When either window crosses **80%** (my pick within Tudor's 75–80%), Appy says one line and
    brings the card up **with a fade-out** (~14 s, like the weather card).
  - Once per window per threshold; a second, last warning at 95% (my call).
  - It follows the self-started rules: not while he's out (said when back if still relevant), and
    said in focus mode as one short line, since running out mid-task matters then.
- **Protocol:**
  - `widget` with `widget: "usage"` and the fields `five_hour` and `seven_day` (each
    `{pct, resets_at}` or null), `updated_at` and `sticky` (bool: true when asked for, false when
    announced, so it fades).
  - `usage_card_close` closes it, mirroring `desk_card_close`.
  - `tests/test_protocol.py` covers both.

## Piece 4: whiteboard capture

**Flow (Tudor's MVP: turned by hand).** Tudor turns Dummy's camera to the board and says "grab
the whiteboard" (optionally "for Fifi").

1. **Frame:** a clean full-resolution still. While Dummy's server runs, a **new endpoint in
   `RobotArmControl`**, e.g. `/still.jpg`, returns the newest raw frame at full resolution with
   no overlays (JPEG q92). When Dummy's server isn't running, Appy's own camera (presence's
   workbench camera object) grabs it, and the builder checks presence opens it at 1080p. Take
   ~3 frames over a second and keep the sharpest (Laplacian variance), so autofocus can settle.
2. **Is it the board?** A cheap check: a large bright region. The model's JSON also returns
   `is_whiteboard`. If not: "I don't see the board. Is the camera turned?"
3. **Straighten and clean:** find the board's four corners and flatten it (OpenCV). If no clean
   quad is found, use the whole frame. Then the standard whiteboard cleanup (divide by a heavily
   blurred copy, normalise), which removes glare gradients and makes the background white. The
   cleaned image goes to the model and the tablet.
4. **Read:** a side call to Gemma, reasoning off, `max_tokens` ~1,500, timeout ~60 s, JSON only:
   `{is_whiteboard, title, lines[], todos[], diagrams[{caption, mermaid}], unreadable[]}`.
   - Copy text exactly; unclear text goes in `unreadable`, never guessed.
   - Measured 6.4 s on the synthetic board.
   - To-dos are only what the board marks as to-dos (a checkbox, "TODO", "- [ ]"). The probe with
     reasoning off left `todos` empty, so a cheap text-only second call, or code rules, may be
     needed to sort lines into to-dos (builder, after T1).
5. **Diagrams:**
   - Each Mermaid block is validated by rendering it with `mmdc` and the system Chrome (the probe's
     `Edge IR` node name, with a space, isn't valid Mermaid, so expect fixes).
   - A failed render gets one retry with the error sent back to the model. If that also fails, the
     tablet gets the cropped photo of that area with "couldn't turn this into a diagram".
   - Rendered as PNG for the tablet.
6. **File on the desk (agreed):**
   - The text goes into a project note under the project named, or General, titled
     "Whiteboard, 12 Dec: <title>", with the Mermaid kept as fenced blocks.
   - To-dos become desk tasks in that project (my call).
   - It's filed right away, with no approval step, like the desk today. Filing is code calling
     `desk_client`, not the model, so it's reliable.
7. **Photo kept:** `~/.local/share/appy/whiteboard/<date>-<hash>.jpg`, outside every git repo
   (images would bloat the desk repo). The note names the file.
8. **Show:** the tablet gets the cleaned photo, the transcription as text, and each diagram.
9. **Say:** one line, e.g. "Got it: three to-dos and a diagram, filed under Fifi. It's on the
   tablet." If parts were unreadable, he says so.
10. **Copy:** "copy that" puts the Markdown and Mermaid on the laptop clipboard, ready to paste
   into Claude.

**Tool:** `whiteboard(project?)`. One tool, with all of the above in code.

**It runs in the background (my call).** A good run is ~15–30 s (frames, the read, diagram
renders, to-do sorting, filing on the Mac), and over a minute on a bad one. That's too long to
hold a turn. The tool starts a job and returns at once; Appy says a short "on it". When the job
finishes, its result line ("Got it: …") is queued as a self-started turn. Like 4.4's timed
reminders, it's **never dropped as stale** and waits behind Tudor's turn if he's talking. It's
said in focus mode too, since he asked for it. Only one whiteboard job runs at a time; a second
"grab the whiteboard" while one runs gets "still reading the last one".

**Turning it back (my call).** While the camera faces the board, Dummy can't see the bench and
presence loses the workbench view; presence already treats a blind camera as "in the room", so
nothing breaks. If the camera still isn't back on the bench after 15 min (Dummy reports its
marker pose unhealthy, or the frames still show the board), Appy says once: "Camera's still on the
whiteboard, by the way."

---

## Order of work (one PR each; version bumps follow 4.4's `VERSION` / `WHATS_NEW.md`)

| PR | Version | What | Needs |
|----|---------|------|-------|
| 1 | jv4.5.0 | Tablet server, pairing, HOME / SHOWN / NOTES, `note` message, copy bubble, "copy that", `show_on_tablet` (text and Mermaid), the Mermaid renderer, the DUMMY tile with `?home=`, measurement requests (`appy-request`), retiring ATLAS's tablet side | — |
| 2 | jv4.5.1 | `look`, the activity watcher and context hint, `apps` | PR 1 (to show screenshots) |
| 3 | jv4.5.2 | Claude Code sessions (`appy-hook`, tracker, "needs you" / "finished" lines) and the usage card | PR 2 (the window watcher, for "is he looking at it"); Tudor's OK to switch the hooks |
| 4 | jv4.5.3 | `whiteboard` (background job) | PR 1, T1 passed, Dummy's `/still.jpg` (a `RobotArmControl` PR) |
| 5 | jv4.5.4 | Screen event lines and the `screen` opener kind | PR 2, **4.4 PR 3 merged** |

New tools in total: `show_on_tablet`, `look`, `apps`, `whiteboard`, and maybe `usage_card`. That's
four or five schemas, roughly 300–450 tokens of the startup budget. The builder measures, and merges `look` and `whiteboard`
into one `look(at)` if the budget is tight.

## Checking it

- Unit tests per PR, never opening a real camera or screen. Fakes for Spectacle, KWin D-Bus, the
  model and the tablet's HTTP.
- `tests/test_protocol.py` gets the new `note` message.
- **Live checks like `dev/check_presence.py`:**
  - "look at this" on a few real screens (reply time, staying factual);
  - five real whiteboards (T1 extended: text accuracy, diagram validity, nothing invented);
  - the tablet page on the SM-T110 itself.
- 4.4's simulated afternoon gets screen events added (PR 4): lines per hour, nothing from browser
  titles.

## Left to the builder

- The exact KWin script and how its D-Bus calls are authorised. The window-to-output mapping, and
  cropping with scaling.
- The friendly-name map and the alias list for apps.
- Whiteboard corner finding and cleanup details. Sorting lines into to-dos (code rules or a
  text-only call) after T1.
- `mmdc` install (pinned, via `npx` or a local `node_modules`) and its Chrome path (PR 1).
- The thresholds: 90 min, 3 days, 15 min, 20 items. Starting values, tuned live.
- Whether `look` and `whiteboard` merge into one tool (budget).
- How SHOWN text is styled on the tablet within ATLAS's CSS.

## Open, for Tudor later

- Motorising the camera mount, so "grab the whiteboard" turns it too (**Tudor**: later).
- ATLAS's AGENTS view (Claude Code sessions waiting, usage) on Appy's tablet: it fits "knowing
  what you're doing". It's a candidate for after 4.5.
