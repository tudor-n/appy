# Appy

A voice-first desktop assistant: Python brain (`main.py`, `agent.py`, `tools.py`, `hearing.py`,
`voice.py`), Rust/GTK4 overlay (`appy-ui/`), Plasma panel pill (`appy-pill/`). README.md has
the overview, PROTOCOL.md the messages between the parts.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests -t .
cd appy-ui && cargo test
```

## Temporary hearing workaround

There's a temporary workaround for the mic hearing the music (`hearing_workaround.py`,
`APPY_MIC_HEARS_MUSIC=1`). The ReSpeaker is here, but it stays until echo cancelling
(`APPY_ECHO_CANCEL`) has held up with the Pebble V3s; until then its rules apply with the cancelling on too, except that his name isn't needed (`judge`, `cancelling`).
Read docs/hearing-workaround.md before touching `hearing.py` or the music forced calls in
`tools.py`. Every piece of it is tagged `HEARING-WORKAROUND(respeaker)`.

## Hearing

One ear for Appy, Dummy and fifi; `hearing.py` knows nothing of robots or routing. `mic.py` picks the mic (`MIC_DEVICE` if listed, else the ReSpeaker XVF3800, else Bluetooth, else the default) and takes one of the ReSpeaker's two channels (`MIC_CHANNEL`, default 1, the right: the left loses his voice over music); `Ear` moves to another mic when its own goes (also one plugged in again: the source's index changed) and back when the ReSpeaker or `MIC_DEVICE` returns, and reopens a stuck one; `on_respeaker()` is also False while Whisper keeps failing. `names.py` says who a line is addressed to (`addressed`, the `APPY` and `ROBOT` patterns; used by the router and the workaround). `echo.py` (`EchoCancel`, `APPY_ECHO_CANCEL=off|copy|board`) gives the board what the speakers play (`copy`: everything plays into our output `appy_speakers`, which feeds the board first and the speakers 20 ms later, in mono); while `active()` (not in the first 25 s after a change: the clocks have to agree), the ear stays open as Appy talks (`Ear.open_while`), and `Said`, `own_voice` and `stop_in` tell his own voice from Tudor's by the words (`main.sort_heard`). `whose.py` does by the sound (`APPY_WHOSE`): `Reference` records what's played (its own `parec`, on `EchoCancel.playing`), and `Whose` judges every chunk in the ear's loop, both channels against it. `Ear.on_over_him(utterance)` is called once as soon as it's sure Tudor talks over him, a line may begin on its word when the VAD misses him over a song, and `Heard.whose` is "tudor", "appy", "speakers" or None (can't tell: the words decide). A stop always goes out first. Every threshold is in `whose.Limits`; try a change on recorded takes with `dev/whose_eval.py` (they're private: never in the repo; `dev/whose_sim.py` makes pretend ones). `squeak.py` (`is_fifi`) drops a line that is only fifi's "fi-fi" voice, after Whisper, never one with "stop" in it. `respeaker.py` (`TwoVoices`, `APPY_ECHO_TWO_VOICES`) keeps the board's setting for two voices while it cancels and puts it back; it and `ring.py` take turns with `ring.USB`. With the cancelling off, `EchoCancel.start` only clears away what a killed Appy left. Over him only stop words count (`APPY_TALK_OVER=stop`, the default: `only_stop` in `main.sort_heard` and `TalkedOver`): a line begun while `Said.talking()` is dropped unless there's a hush in it (`hush_in`), and `on_over_him` isn't wired. With `APPY_TALK_OVER=all`, talked over, he falls silent (`APPY_FALL_SILENT`, default on): `Ear.on_over_him` (from `whose.py`, never plain VAD) pauses `voice.Speaker` mid-word, and `talked_over.py` (`TalkedOver`; its docstring has the rules) carries on or cuts the turn once the line is sorted (`main.who_for`). A cut turn keeps only what was heard (`Agent.cut_short`), the model is hung up on (`model_stream.py`), and tools always finish; how far he got is told in the next user message, never in his own line (Gemma copies it). A turn that says something must call `talked_over.turn_started()` before and `turn_over()` after, and count as told only what `told()` says. Measured with `dev/echo_test.py`: `docs/hearing-workaround.md`; the board plays 16 kHz only. `ring.py` (`Ring`, `APPY_RING`) lights the board's LEDs towards the voice over USB, on its own thread; it saves nothing on the board. Only `main.py` wires these, not `lite.py`. Tests never open a mic, run `pactl` or touch USB.

## Music taste (`taste/`)

`taste/` holds the DJ's taste: `library.py` (index of his library), `match.py` (mishearing fix),
`tags.py`/`vibes.py`/`llm.py` (artist vibe tags from the local model), `picker.py` (song picks),
`playlists.py` and `radio.py` (playlists, Appy Radio), `autodj.py` (keeps songs lined up),
`note.py` (the `music` memory note, Dislike lines), `discovery.py` (new songs), `history.py`.
`dj.py` wires them into the music tools.
**Never set a Spotify player's MPRIS volume many times in a row:** each one is a request to Spotify, which
then refuses everything, plays too (429, 1 Jan 2027). `dj.Ducker` fades the player's sound stream
instead (`sound_stream.py`, `pactl`), and sets the volume once each way where there's no stream.
PipeWire remembers a lowered stream after it closes, so the ducker puts it back (`tick`, `recover`).
The auto-DJ's songs never reach the conversation: `tools.song_note` looks the song up for a turn
that talks about the one playing without naming it, as that turn's `hint` (`main.py` and `lite.py`).
"What's this song called?" as his whole message forces the look-up (`_WHAT_SONG`, in `_MUSIC_CONTROLS`); a looser question or a short answer ("the current one") gets the hint (`_SONG_ASKED`), also that nothing is on.
It only looks. A remark it missed goes in `tests/test_song_note.py`'s `ABOUT_IT` first, a question in `ASKED` or `POINTED`.

## Claims without a call

`claims.py` (`ClaimCheck`, the agent's `on_no_call`): after a turn of Tudor's with no tool call, a reply that sounds like "I did / I'll do it" is judged by the model in a side call on a background thread. One check at a time. It logs (`claim` in the session log; `unbacked: null` is one that wasn't judged), and what was only claimed is done after all (`redo`, `APPY_CLAIM_REDO=0` turns it off); `APPY_CLAIM_CHECK=0` turns it off. Only `main.py` wires it, not `lite.py`. A phrase it missed goes in `tests/test_claims.py`'s `LIVE` first.

## The prompt's order

`prompt_parts.py`: `build` splits the prompt into `fixed` (the system message) and `facts` (sent after the tools by `Agent.request_messages`, never in `Agent.messages`), for `main.py` and `lite.py`. Anything that can differ between two launches belongs in `facts`, or the Mac reads everything again (~10 to 20 s). `self_block` is there too, after the memory: before it, old notes won over it. Tools that depend on what's running go in `varying`. `appy_memory/warm.py` (Python 3.9, `POST /warm`) keeps the fixed part in the model's cache; it must never get memory text. Tests that look at what the model was sent use `tests.fakes.prompt_sent`.

## What he knows about himself

`self_block.py`: the `[You, right now]` block of the system prompt, for `main.py` (`at_start`) and `lite.py` (`self_block`): where he runs and what he does unasked, only what's switched on, and that it's finished. Standard library only (lite imports it). A new part of him that works without being asked gets a line there, behind its switch, and a case in `tests/test_self_block.py`.

## Memory corrections

`appy_memory/consolidator.py` keeps journal news out of the memory notes, but `correct` lets it replace or remove note lines it shows are no longer true: a model call of its own names the edits, code makes them (exact lines only, at most `MAX_EDITS` per piece of news, never a new line).

## Desk

The desk (tasks, reminders, project notes): `desk_client.py` (HTTP client, `DESK_RULES`, the projects block), `desk_view.py` (the overlay card and pills), `desk_attach.py` (attaches a named project's spec to a message), `appy_memory/desk.py` and `appy_memory/desk_files.py` (the Mac-side store and file format). Each project's newest journal entries go under it in the prompt's project list (`DeskView.news`, the `latest:` lines), read when the prompt is built. A `desk` read that names no part gets the one his own words name (`tools.named_part`), else the spec.

`appy_memory/threads.py` is the Mac's idle pass over each project's notes and journal: the loose ends, and the settled lines (what a later line or a release shows as built, fixed or replaced). One question proposes the settled pairs, a call of its own confirms each, and the verdicts are kept in `threads.json`. The release notes (`WHATS_NEW.md`, only for `RELEASES_FOR`) come from `startup.send_releases`, only from the launcher's checkout. `GET /desk/threads` gives `threads` and `settled`, `POST /desk/releases` takes the notes: all are kept, the model reads the newest `RELEASES_CAP` characters, and a pair whose line or evidence it wasn't shown keeps settling its line.

## 3D printer

The Bambu A1 over local MQTT: `printer.py` (the connection, the summary, `detail()` for the Lab Hub (plate, nozzle, filament, temperatures, speed: what the report carries, never the slicer's settings), print events, what was told, the `printer_status`/`printer_light` tools), `printer_news.py` (when a print event is said on its own). The access code never goes in a log, a test or the repo.

## Tablet

The workbench tablet as Appy's screen (`tablet/`): `hub.py` (the `Tablet`: what's shown, notes, requests, pairing codes, the long-poll), `server.py` (the stdlib HTTP server on 8003 and its LAN guard), `store.py` (SHOWN items, `add_image`/`add_text`), `markdown.py` (Markdown to blocks the page draws with text nodes), `mermaid.py` (`render_mermaid`, `Diagrams` with one model fix), `notes.py` (notes, measurement requests), `pairing.py`, `view.py` (the page's state), `clipboard.py` (Klipper), `voice.py` ("pair the tablet", "copy that", the note line, the request turn), `web/` (the page: ES5 only, text as text nodes, `node --test tablet/web/tablet.test.mjs`). `bin/appy-request` posts a measurement request. Tests never talk to the real tablet, Klipper or Chrome.

## Lab Hub

The board in the lab (a kiosk laptop on the 60" TV; its app is the separate lab-hub repo) as Appy's second screen: `lab_hub.py` (`LabHub`: the sources read on a background thread, each on its own schedule and in its own try, the snapshot and its long-poll, the chat and state from `UiBridge.add_tap`; the card readers; `build()`), served by the tablet's server as `/api/tablet/hub` and `/api/tablet/hub/wait` behind the tablet's pairing ("pair the hub" gives the code). `UiFeed` is Appy on the board, the overlay's twin: every message the overlay is sent, long-polled at `/api/tablet/hub/ui`, and the board's clicks back through `UiBridge.handle` (the same code as the overlay's WebSocket). `/api/tablet/hub/switch` is its strip panel (`strip_switch`); `/api/tablet/hub/desk` opens a project in its PROJECTS card (`desk_build`, the desk card's payload shown nowhere else). Its drops are what Appy has put on the tablet (`drops_card` from `ShownStore.shown()`, `LabHub.drop` for `/api/tablet/hub/drops/<id>`; never a kept-but-unshown screenshot). `farewell.py` tells it Tudor's gone (`tell_board`: the board-only `goodbye`, its screensaver comes on): after presence's bye, and after a turn of his that was only a goodbye (`is_farewell`, a pure whole-line match: when unsure no; a new phrase goes in `tests/test_farewell.py`'s lists first), in `main.py` and in `lite.py`. Its smartboard's pictures come from `screenshots/` (`UiFeed.push`'s board-only `smartboard_push`, `UiFeed.board_replay`, `LabHub.picture`/`smartboard_ack`/`smartboard_page`, the `pictures` card; the overlay's panel messages are `OVERLAY_ONLY`). `/api/tablet/hub/dummy` wakes Dummy (`LabHub.dummy`, `Robots.wake_for_hub`): it moves the arm, so it's only there with `APPY_HUB_WAKE=1`, and only fakes ever call it in tests. `DJ.hub_now` is its NOW PLAYING (MPRIS only, never the Web API). Its `workstation`, `nas` and `mac` cards are `lab_hosts.py` (`HostPoller`, one thread per host so a slow one never holds up a snapshot; the workstation read locally from /proc, statvfs and nvidia-smi (never while the dGPU is runtime-suspended), the NAS through PCP's pmproxy, the Mac through LM Studio's REST and one read-only ssh call). Its `dummy` card's uptime and arm link are the last `/appy/state` the robot link read (`RobotLink.last_state`, re-read by the event pump after `live`, `arm` and a wake-up or bedtime's `done`; `DummyState` asks again off-thread when it's a minute old). Its `model` card (what's open in Bambu Studio, what's printing) and `/api/tablet/hub/model/<id>` are `bambu_model.py` (`BambuModel`, its own thread: finds the running Bambu Studio in /proc, reads its live project folder there, or the STL it was started with, and makes one plate's STL in `~/.cache/appy/models`; the print keeps the geometry it started with in `printing.json` there). Bambu Studio's process and files are READ ONLY; `APPY_BAMBU_MODEL=0` turns it off; its tests make their own 3MFs, STLs and /proc. `APPY_LAB_HUB=0` turns it off. Tests never reach a real desk, printer, strip, arm, NAS or Mac, and never read this machine's /proc or run nvidia-smi (every fetch, ssh call, file read and subprocess is a fake).

`handover.py` (`Handover`) is what this Appy and the board's lite one (on its laptop, while the workstation is off) tell each other when the board switches: the recent chat, mode and effort, which print events (`Told.merge`; a pause as `paused@<epoch s>`, since a print can pause twice) and reminders (`Alarms.merge`) were told. hub-server carries it through `/api/tablet/hub/handover`; its `rev`, `ready`, `state` and `bye` are also how hub-server picks who's the board's Appy. Received chat goes to the model at the end of the history (`Agent.take_over`, between turns) and to the board sorted by time (`UiFeed.take`, a new `boot`). Self-started turns wait up to `GREETING_WAIT_S` for the first one, only when hub-server has asked for this Appy's (`ASK_WAIT_S` when it did last time: `~/.local/share/appy/board-asked`).

`song_carry.py` (`SongCarry`) makes the song go along at a switch: the player watcher notes it, the handover document carries it (`song`), `DJ.play_on` goes on with it.
`lite.py` (`Lite`) is that lite Appy, its own program on the laptop (127.0.0.1:8005, `requirements-lite.txt`): the same agent, tools, tablet server and `LabHub`, wired without ears, cameras, desktop, Claude sessions or Dummy. `lite_music.py` (`LiteMusic`) is his music: the same `dj.py` and `taste/` with a spotifyd of his own ("Appy lab", straight to the TV's ALSA output, a private D-Bus daemon), running only while the board is his; a change to how `main.py` wires the DJ may be due there too. The laptop has Python 3.13 (Debian 13), so what it imports must load there too: annotations aren't lazy without `from __future__ import annotations`. **What it imports must not need OpenCV, torch, onnxruntime or sounddevice** (`tests/test_lite.py` checks; `tablet/store.py` imports OpenCV where it's used). hub-server tells it its `Role` (`/api/tablet/hub/role`): on standby it makes no model, memory, desk or strip call (`LabHub.gate`, `LabHub.allow`), only the printer (its own MQTT client id, `appy-lite`: two clients with one id throw each other off), the NAS and the Mac are read. Active, one worker (`step`) runs the turns and `tick` queues what's to be told: no zones, only the board's screensaver (`here`), and all that was held comes in one message, told only if the screensaver is still off when it's out (in focus, starts and finishes wait for banter, as on the workstation). A stint starts with fresh memory, projects and attachers (`_load`, asked again while the Mac is away) and only the recent chat (`_trim`). `LITE_MAC_SSH` (`lab_pollers`) is the ssh host for the Mac's card, whose key can only run `lab_hosts.MAC_SCRIPT` (`python lab_hosts.py --mac-script` prints it for lab-hub's `lite-stats.sh`); without it there's no ssh. `GuardedStrip` refuses to switch Dummy's outlet (or all of them) off. A new tool for Appy isn't lite's until its schema is added in `Lite.__init__`.

`workstation_stats.py` is this machine's figures for the board while Appy is off: `GET /stats` on port 8006 behind a token, its own program (the user unit `systemd/appy-stats.service`, installed by lab-hub's `lite-stats.sh`), stdlib plus `lab_hosts.py` only. The unit shows it just those two files and the token, so **a new import there needs a line in the unit**. After changing either file: `systemctl --user restart appy-stats`. Tests never read this machine or run nvidia-smi.

`lite_voice.py` (`LiteVoice`) is his voice: sentences go to the Mac (`appy_voice/`) one ahead, and to the TV through ctypes ALSA (`find_output`, as the music). `cut()` silences the rest of a reply (typed something, screensaver, the board's voice button in the role call, the workstation back), `begin()` allows the next; without the Mac it's text only. `LiteMusic.ducker` turns the music down.

`appy_voice/` is the lite Appy's voice on the Mac mini, a service of its own (`engine.py`: Kokoro in a child process, in memory for `HOLD_S` after the last `/hold` or `/speak`, gone at once under memory pressure; `server.py`: the HTTP side; `deploy/deploy.sh`, which Tudor runs). It never logs what he says. Its tests run on the Mac too, so they import nothing else from this repo.

## Screenshots

One list of every screenshot (`screenshots/`, jv4.6.3): `library.py` (`Library`: Tudor's folder `~/Pictures/Screenshots` (`APPY_SCREENSHOTS_DIR`), Appy's looks and whiteboard photos from the tablet's store, pages back from the Lab Hub's smartboard in `~/Pictures/Smartboard` (`APPY_SMARTBOARD_DIR`, kept forever); ids `m-`/`a-`/`b-`; thumbnails on a background thread; the PNG copy the board gets; the sent log and the board's strip; `sweep` deletes the cache's stale thumbs and unused board copies at start and daily), `thumbs.py` (fitted copies), `smartboard.py` (`Smartboard`: pushes the board acks, `pending.json`, a `full` ack's line), `send.py` (`Sender.send(id, to)`: one send for voice, click+voice and a drag), `panel.py` (`Panel`: the overlay card's state, the selection forgotten on close; the library is read outside its lock, as the overlay's clicks arrive on the WebSocket's loop), `__init__.py` (`build`, `Screenshots.attach_hub`: the hub's feed, routes and `pictures` card). `tools.send_screenshot` (the model's call, never forced (jv4.6.5), so it goes with other calls in one turn; never sends unless his turn's own words name the place: smartboard / the board / TV, or tablet; a self-started turn has none). `tools.screenshots_panel(open)` (the model's call, never forced (jv4.6.6): "show me my screenshots", "close the screenshots", however it's said and with other asks in the same turn; a self-started turn neither opens nor closes it). A turn that names his screenshots now (`_PANEL_NAMED`, not in a clause for later) is never forced either, so no music, weather, look or apps route takes it. A turn that also aims a send at the smartboard, the board, the TV or the tablet (`_SEND_AIMED`) is never forced (`forced_call` returns None), so the model does every ask in it; a send inside a clause for later ("remind me in 20 minutes to send it to the smartboard": `_said_for_now`) isn't a send now: that turn is forced as before, and `send_screenshot` refuses it. With a selection in the open panel, `show_on_tablet("last_look")` sends that one too (`_send_selected`, shared with `send_screenshot`). "Smartboard" is the Lab Hub's board on the TV; "whiteboard" stays the camera capture (`whiteboard/`). Tudor's screenshot folder is READ ONLY: never write, move or delete there. `APPY_SCREENSHOTS=0` turns it off. Tests never reach a real clipboard, screen, board, tablet or his real `~/Pictures` (temp dirs and fakes).

## Whiteboard

Whiteboard capture (`whiteboard/`): `frames.py` (Dummy's full frame, else Appy's own camera borrowed from presence), `board.py` (OpenCV: sharpest frame, board check, corners, cleanup, crops), `read.py` (the Gemma side call, to-do rules, the Markdown), `job.py` (the background job: one at a time, desk filing, tablet, "copy that", the camera reminder), `lines.py` (the self-started turns, source `whiteboard`). `dev/check_whiteboard.py` is the live check. Tests never open a camera or call the Mac.

## Presence

Where Tudor is in the room (`presence/`): `cameras.py` (finding the laptop and workbench cameras, sharing the workbench one with Dummy), `models.py` (YOLO person detector, YuNet/SFace faces), `tracker.py` (who is who across frames), `places.py` (desk, workbench, corner, out), `hub.py` (what Appy asks; a blind camera means "in the room"), `watcher.py` (the camera loop), `turns.py` (hello, bye, remark and break turns), `byes.py` (the ready-made bye lines), `remarks.py` (when a place remark or break nudge is due), `openers.py` (when Appy starts a conversation, and which kind), `topics.py` (what about: settled lines are left out, except as a moment; `Answered`: a topic he answered rests 30 days, `GreetingSeeds.rest`, for the greetings too), `state.py` (what's on, for a remark's offer), `scene.py` (the hallway and furniture the detector takes for people), `setup.py` (`appy --setup-presence`). Tests never open a real camera.

What counts hours (how long he was away, once in half an hour, since when a session waits) reads `clocks.since_boot`: `time.monotonic` stands still while the laptop sleeps.

## Screen sight

`look.py` (the `look` tool: Spectacle screenshot, cropped to the active window's monitor, described by Gemma in a side call), `activity.py` (what Tudor is in, from a KWin script's window events: current app, Claude Code project, today's time, the `now` hint, `is_looking_at` for Claude sessions), `kwin.py` (KWin scripting and the `org.appy.Activity` D-Bus service), `kwin_scripts/` (the watcher, close and raise scripts), `apps.py` (the `apps` tool: open via .desktop matching, close via `closeWindow()`, list). `presence/screen.py` (screen remarks: the stretch, opened-app and back-to-a-project event lines and the `screen` opener kind, said through 4.4's opener machinery in `presence/remarks.py`). Tests never touch the real bus, KWin, Spectacle or the Mac.

## Handwriting

`handwriting.py` (what Tudor writes on the lab board with the Wacom pen → text: one side call to Gemma with his library's artists along; both Appys, `POST /api/tablet/hub/read`). `dev/check_handwriting.py` tries it on a real Smartboard page; run it after touching the prompt.

## Overlay screenshots card

`appy-ui/src/shots.rs` is the overlay's screenshots card (the `screenshots`, `screenshots_close` and `screenshot_sent` messages in; `screenshot_select`, `screenshot_send` and `screenshots_closed` out): a grid of thumbnails read from the local files a batch per idle callback, a click that selects one and copies its image (the file's bytes, read off the main thread, on GTK's clipboard), a drag that offers the file, and the Smartboard and Tablet drop targets that show only during a drag, in a strip of their own beside the card (never over a thumbnail). Look at it without the desktop under GTK's Broadway backend, against the mock, on ports of your own (never 8001-8004; Broadway's page is 8080 + the display number); `dbus-run-session` keeps the test copy from re-activating the running overlay (same application id):

```sh
gtk4-broadwayd :21 &                                     # http://127.0.0.1:8101/
MOCK_PORT=8721 .venv/bin/python dev/mock_backend.py --shots &
cd appy-ui && GDK_BACKEND=broadway BROADWAY_DISPLAY=:21 APPY_WS_URL=ws://127.0.0.1:8721/ws \
  APPY_PILL_ADDR=127.0.0.1:8722 dbus-run-session -- cargo run
```

Broadway has no drag and drop (a drag there aborts GTK), so the card starts none there: dragging out and the targets are tried on the desktop. Broadway's clipboard is the page's, never the desktop's.

## Claude Code

Claude Code sessions and plan usage (`bin/appy-hook` posts hooks and the status line to
`claude_server.py`, 127.0.0.1:8004): `claude_sessions.py` (the tracker), `claude_usage.py` (the
usage store, the `usage` card, "show my usage"), `claude_news.py` (when "needs you", "finished"
and running hot are said), `claude_watch.py` (wires them, the tablet badge). Tests never touch
the real `~/.claude`; `dev/claude_settings.py` only prints the proposed settings.

## Robots

Dummy (the arm, RobotArmControl's `/appy` API) and fifi (`robots/`): `link.py` (HTTP + event pump), `dummy.py` (wake-up, bedtime), `fifi.py` (offline until `FIFI_URL`; `load` looks in her log before sending a lost one again, and says so when nobody can know), `fifi_link.py` (her address: a `.local` name is looked up on its own thread, as that takes 5 s while she's off), `fifi_lines.py` (what he put in her, said in focus; in banter the model calls `fifi_load`, never forced: try a change to its description with `dev/check_fifi_tools.py`), `fifi_watch.py` (the one thread that asks how she is, every 15 s: the board's card, the model's status, and `Robots.fifi_note`: how she is now, given along with each turn of his about her, as the model answers from its first look otherwise; `lite.py` has one for the card), `fifi_battery.py` (pure rules: charging, which reminder is due), `fifi_news.py` (says them, source `fifi`), `router.py` (each heard line before the model: stop, focus names (by `names.py`; a line naming nobody is dropped, unless within 8 s of an exchange: then it's for whoever that was with), two-ear dedupe, echo; Dummy's own ear rests while the ReSpeaker works, `ear=1` in the event poll), `intents.py` (forced calls), `__init__.py` (`Robots`: tools, reports, and dropping what Tudor asked before a stop, `_stopped_since`, or a line that waited over `LATE_S`). Tests never reach a real robot, strip or app.
