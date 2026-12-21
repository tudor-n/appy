# Appy wire protocol

Three processes talk over localhost:

```
 Python brain (main.py)  ──WebSocket :8001──▶  appy-ui overlay (Rust/GTK)  ◀──HTTP :8002──  appy-pill (Plasma QML)
```

The Python side is the WebSocket **server** (`ui_bridge.py`); the overlay connects as a
client and reconnects every 2s if the backend is down. Every message is a JSON object
with a `type` field.

The Rust types live in `appy-ui/src/protocol.rs`. `tests/test_protocol.py` fails if the
Python and Rust lists of expressions, efforts or states drift apart.

## Backend → UI

| `type`       | Fields                                   | Meaning |
|--------------|------------------------------------------|---------|
| `wake`       | —                                        | The mic heard speech start. The mascot switches to its listening face. |
| `transcript` | `text`, `is_final` (bool)                | What the user said. `is_final: false` is reserved for live partial transcripts (shown in the input field); the backend currently only sends final ones. |
| `status`     | `state`, `label`                         | See states below. Busy states (`booting`, `thinking`, `compacting`) add an animated pill to the chat, e.g. "thinking..." → "thought for 3s". |
| `response`   | `text`, `expression` (optional)          | A reply bubble. `expression` sets the mascot's face. |
| `effort`     | `value`                                  | Current reasoning effort; sent on connect and after every change so all UIs agree. |
| `mode`       | `value`                                  | Appy's mode, `banter` or `focus`; sent on connect and whenever `set_mode` runs. The mascot rests on the `focused` face in focus mode (`neutral` in banter), and every reply in focus mode carries `expression: "focused"`. |
| `context`    | `tokens`, `limit`                        | How full the conversation is: `tokens` is its size without the fixed system prompt and tool schemas, `limit` the room it has before it's compacted automatically (`COMPACT_AT` minus that fixed part). The compact ring on the input pill fills clockwise from 12 o'clock towards it. Sent at startup, after every turn, after every compaction and after a press of the ring; replayed to UIs that connect later. |
| `widget`     | `widget` (kind) + that kind's fields     | A card Appy pops out next to himself. Kinds: `weather` with `city`, `temp_c` (the high, for a forecast day), optional `low_c` and `when` (short weekday, forecast days only), `condition`, `icon` (`clear`, `clear_night`, `partly_cloudy`, `partly_cloudy_night`, `cloudy`, `fog`, `drizzle`, `rain`, `snow`, `thunder`; unknown names draw as a cloud). Sent when `get_weather` runs. `music` with `title`, `artist`, `state` (`playing`, `paused`; unknown values draw as paused) optional `repeat` (bool, default false: the song is on repeat, a small loop mark on the card) and optional `context` (the playlist or album it plays from, a small third line; when the track isn't known yet the playlist is the `title`): what's playing (Appy's player or Riff), sent when `play_music` starts something, on `music_control` `now_playing`, and when the auto-DJ moves on to its next song; when both are up they stack beside Appy, music on top. Each card flies back into Appy on its own after ~14s or when clicked. |
| `memory_proposals` | `items`: list of `{slug, title, summary, before, after, stale, error}` | Everything the consolidator learned that waits for review (the whole list each time; empty means none). `before`/`after` are the full note; `stale` means the note changed and the proposal is being redone; `error` is why the last decision on it failed. Sent on connect (replayed like `status`), after every decision, and when the 60s poll sees a change. The overlay shows them one per page in the memory panel above the chat. |
| `memory_committed` | `kind` (`remember`, `forget`, `approved`, `edited`, `undo`, `auto`), `summary`, `facts` and `dropped` (optional lists: the sentences the change added and removed), `commit` (optional: the change's commit) | Something was just written to long-term memory, or undone. `auto` is a commit the Mac made with auto-approve on (seen by the 60s poll). Changes within 4 s of each other (with nothing else in the chat between them) share one centred pill: "Remembered 3 facts", "Forgot a fact", "Undid a change". Hovering it unfolds the facts (removed ones struck through; the summary when a change has none). Its Undo sends one `memory_undo` naming the pill's commits (one plain `memory_undo` per change when a change has no commit); once clicked, the pill takes no more changes. Only the newest pill's Undo is live, and an "Undid" pill offers "Undo earlier". |
| `memory_error` | `text` | A memory action failed (e.g. an undo refused because something newer changed memory, or the Mac unreachable). Shown as a notice pill in the chat. |
| `widget` (`widget: "desk"`) | `view` (`agenda`, `projects`, `project`) + that view's fields. `agenda`: `title`, `items` (`{id, text, kind, label, prio, overdue, project}`; `kind` is `task` or `reminder`; `project` is the project's title or null), `more` (items left out: the card gets up to 100 and scrolls). `projects`: `projects` (`{slug, title, open, changed}`). `project`: `slug`, `title`, `part` (`overview`, `spec`, `tasks`, `journal`, `notes`) and by part: `overview` has `about` (the spec's About/Description/Summary/Purpose/Goal line, or ""; the `spec` tab leaves that line out), `sections` (a few other spec lines), `items` + `more` (the next open tasks), `open`, `changed` and `days` (the newest journal day's last entries); the others `sections` (`{name, lines: [{key, value}]}`; the spec's one list is the section named `""`, drawn without a heading), `items` + `more` (tasks), `days` (`{date, entries}`), `lines` (`{date, text}`, notes) | The desk card: tasks, projects or one project's tab. Sent again (and replayed to a client that connects later) whenever the open card changes. It opens and closes only when asked, or by a click on a project row, tab or the back button. An unknown `view` is drawn as the agenda. |
| `desk_committed` | `kind` (`add`, `done`, `undone`, `change`, `delete`, `undo`), `summary`, `commit`, `what`, `detail`, `new_project` (all three optional) | A desk change, as a chat pill. `commit` lets its Undo name exactly that change. `what` (`task`, `reminder`, `note`, `journal`, `spec`, `project`) lets the pill count changes ("Filed 2 tasks", "Marked a task done · created a project"); `detail` is the change's line when the pill unfolds (else `summary`); `new_project` is the title of a project the change made. |
| `widget` (`widget: "usage"`) | `five_hour`, `seven_day` (each `{pct, resets_at}` or null: `pct` is the percent used, null once that window has reset since the last reading; `resets_at` is Unix seconds), `updated_at` (Unix seconds or null: when the numbers came in), `sticky` (bool) | Claude's plan usage (`claude_usage.py`): two bars with their percentage and "resets 16:40" / "resets Mon 09:00", and "updated N min ago" when the numbers are over 10 minutes old. A bar turns warm from 80%. `sticky: false` (what the brain sends, for the `claude_usage` tool and for a running-hot warning): it flies back after ~14 s like the weather card. `sticky: true` (not sent since 19 Dec; the overlay still supports it): it stays until `usage_card_close` or a click, and is replayed to a UI that connects later; a non-sticky card doesn't take the stickiness away from one already up. It sits beside Appy clear of the weather/music column, the desk card and the chat. |
| `usage_card_close` | — | The usage card was asked to close ("put it away"). Also sent on connect while no sticky usage card is up. |
| `desk_card_close` | — | The desk card was asked to close. Also sent on connect while no card is open, so a card left by an earlier brain run closes. |
| `desk_error` | `text` | A desk action failed (a click, an undo): shown in the chat. |
| `note`       | `id`, `text`, `at` (`"14:02"`)            | A note typed on the workbench tablet. Shown on Appy's side as a "from the tablet · 14:02" bubble; clicking it copies `text` to the clipboard (the header says "copied" for 2 s). Not replayed to UIs that connect later. |
| `memory_settings` | `auto_approve` (bool) | The memory service's settings. Sent on connect (replayed) and after every change; the overlay passes it to the panel pill. |

**States:** `idle`, `listening`, `booting`, `thinking`, `compacting`, `speaking`.
On the Python side `StatusTracker` (`status.py`) is the only thing that sends
`thinking`/`speaking`/`idle`. It combines the turn phase from the agent with whether the
speaker still has text queued or playing. `speaking` is only sent once the audio is
actually playing; a reply that's still streaming or being synthesised shows as `thinking`.
`booting` is sent with `StatusTracker.announce`.
`compacting` is a tracker phase, set while older turns are summarised between turns.
After a `wake`, the tracker never sends `idle` until the user's turn starts (or the speech is
discarded as noise), so a late end-of-audio or end-of-compaction can't cancel "listening".
The bridge replays the last `status` (after `effort`) to every UI that connects, so an overlay
that connects mid-boot still shows "loading…" and the mascot's loading bar.

**Expressions:** `neutral`, `happy`, `excited`, `curious`, `surprised`, `focused`,
`skeptical`, `irritated`. The LLM picks one by starting its reply with a tag like `[happy]`, which
`ExpressionTagParser` strips before the text is shown or spoken.

## UI → backend

| `type`       | Fields   | Meaning |
|--------------|----------|---------|
| `user_text`  | `text`   | A typed message. Queued like a spoken one. The other screen shows it too, as a `transcript`: the Lab Hub's goes to every UI (the board draws it when it comes back), the overlay's only to the hub's feed (the overlay draws its own). |
| `set_effort` | `effort` | One of `none`, `low`, `medium`, `high` (passed to the LLM as `reasoning_effort`). |
| `compact`    | —        | The input pill's ring: fold everything but the latest exchange into the session summary now. Queued like a turn, so it runs after the current answer; the ring stays lit until the next `context` arrives, and the UI follows the `compacting` status. |
| `memory_decision` | `slug`, `decision` (`accept`, `deny`, `edit`), `text` and `before` (edit only: the full edited note, and the note as the panel showed it when editing started) | A button on the memory panel (Approve all sends one `accept` per proposal). The backend forwards it to the memory service; code applies it, never the LLM. An edit is refused if the note changed since `before` (so a fact remembered meanwhile isn't overwritten); the panel keeps the typed text and shows the error. An edit of a proposal whose note changed before editing started is carried over to the note as it is now (facts remembered since are kept). |
| `memory_auto_approve` | `on` (bool) | The panel pill's "Auto-approve memories" item. The backend sets it on the Mac and answers with `memory_settings` (the Mac's real value, also when the change failed). |
| `memory_undo` | `commits` (optional: the changes to undo, newest first) | A memory pill's Undo: revert the newest memory change that hasn't been undone. Only the newest pill's button is live, and each works once; the "Undid" pill's "Undo earlier" goes further back. Undoing an accepted or edited proposal puts it back in the panel; undoing an `auto` one just reverts it. With `commits`, the backend undoes exactly those (`POST /undo {"expect": sha}` per commit) and stops with a `memory_error` if something newer changed memory in between. |
| `desk_done` | `id` | A tick on the desk card (item id, e.g. `t-1a2b`). |
| `desk_undone` | `id` | Un-tick it. |
| `desk_open` | `slug`, `part` (optional: `overview` (the default), `spec`, `tasks`, `journal`, `notes`) | A click on a project row or tab: the backend answers with a new desk card. |
| `desk_projects` | — | The project view's back button: the backend answers with the projects card. |
| `desk_undo` | `commits` (optional: the changes to undo, newest first) | A desk pill's Undo: revert the newest desk change, or exactly `commits` (each as `expect`), stopping with a `desk_error` at the first that can't be undone. |
| `usage_card_closed` | — | The usage card was clicked away, so the brain no longer takes "put it away" for it. |

## Tablet server (HTTP, port 8003)

`tablet/server.py`, the workbench tablet's page and API (README, "Tablet"). It listens on
`APPY_TABLET_HOST` (default `0.0.0.0`). From another machine only `/tablet`, `/tablet/*` and
`/api/tablet/*` answer, and the `/api/tablet/*` calls other than `pair` need the pairing cookie
(`appy_tablet`; 401 without it). Everything else is loopback-only (403). The `Host` must be an IP
address (`localhost` on loopback), a POST's `Origin` (when sent) must match it, and a POST body
must be `application/json` (415). Errors are `{"error": "..."}` with 400 (bad input), 404, 409
(already answered) or 500.

| Request | Response |
|---------|----------|
| `GET /tablet` | The page (HTML5 AppCache manifest `/tablet/appy.appcache`, so it opens with Appy off). |
| `GET /api/tablet/state` | Everything the page shows: `version`, `clock`, `device`, `appy` (`state`, `label`), `badges` (`{key, text, attention}`), `shown` (newest first: `id`, `kind`, `type` `image` with `url`, `w`, `h` / `text` with `blocks`; `caption`, `label`, `when`), `notes`, `requests`, `dummy` (`url`, `ok`, `label`), `units`. |
| `GET /api/tablet/wait?since=<version>` | The state once `version` passes `since`, or after 25 s. |
| `GET /api/tablet/shown/<file>` | The image of an item on SHOWN (or a diagram in one); 404 for anything else, a screenshot kept without being shown included. |
| `POST /api/tablet/pair` `{code, name?}` | Sets the cookie; `{"device": …}`. |
| `POST /api/tablet/notes` `{text, client_id?}` | 201 `{"note", "duplicate": false}`; a resend with the same `client_id` is 200 with the first note. |
| `POST /api/tablet/notes/<id>/delete` | `{"ok": true}`. |
| `POST /api/tablet/requests/<id>/answer` `{answers: {"<item number>": "value"}, client_id?}` | 201: the answers become a note (`Measurements: <title> (<project>)`, `- item: value` lines, `(not answered: …)`). |
| `POST /api/tablet/requests/<id>/dismiss` | SKIP. `{"ok": true}`. |
| `POST /api/requests` `{title, items, cwd?}` (loopback) | 201 `{"request": {id, title, items, project, status: "open", …}}`. `bin/appy-request` sends it. |
| `GET /api/requests/<id>?wait=<s>` (loopback) | The request, once it's `answered` (with `answer`, the note's text) or `dismissed`, or after `wait` seconds (at most 60). |
| `GET /api/tablet/hub` | The Lab Hub's snapshot (`lab_hub.py`; 404 with `APPY_LAB_HUB=0`): `v`, `at` (epoch s), `appy` (`state`, `lines`: the last 6 `{who: "you" \| "appy", text, at}`, `version`), `cards` (each only once its source has worked: `printer` `{state, file, percent, minutes_left, layer, layers, error, plate, nozzle_mm, filament, temps, speed, started_at}` (the last six from `Printer.detail()`, each null when the report doesn't say: `plate` a number, only when the gcode file is named `…plate_N.gcode`; `nozzle_mm` e.g. 0.4; `filament` `{type, name, color: "#rrggbb" \| null, remain: percent \| null}` or null, the AMS tray `ams.tray_now` names or the external spool (whose `remain` is always null); `temps` `{nozzle, nozzle_target, bed, bed_target}` (°C; the readings to the nearest 5, the targets as set) only while preparing, printing or paused, else null; `speed` `silent`, `standard`, `sport` or `ludicrous`; `started_at` epoch s (assumed from `gcode_start_time`; it stays after the print). Assumed, as the report's documentation doesn't say: `tray_now` 255 = nothing loaded, `remain` -1 = unknown. The slicer's settings and Z aren't in the report), `music` `{title, artist, playing, player}` or null, `todo` `{total, items: [{id, text, label, overdue, prio, kind, project}]}`, `projects` `[{slug, title, open, changed}]`, `agents` `[{name, branch, state, since}]`, `home` `{led, outlets: {name: bool \| null}}`, `strip` (below), `nas` and `mac` (below, with `hosts`: `lab_hosts.py`), `dummy` `{up}` (with APPY_HUB_WAKE=1 also `can_wake` (false while `up`), `waking`, `error` `{text, at} \| null`, cleared once he's `up`: below), `drops` (below)), `stale` (the cards whose last read failed: they keep their last good value). |
| (the snapshot's `nas` and `mac`) | The NAS and the Mac mini (`lab_hosts.py`), each polled on its own thread (the NAS every 60 s, the Mac every 30 s) so the snapshot never waits on them. Each has `up` and `seen_at` (epoch s it last answered, or null). `up: true` adds what it said; after one missed poll the card keeps its last value and is in `stale` (and the next poll comes 10 s later); after two in a row it's just `{up: false, seen_at}` (asked again at the usual period); before the first poll the card is absent and its name is in `stale`. `nas`: `share` `{mount, used, total}` (bytes; the share `NAS_SHARE`, default `/mnt/vault`; null when that mount isn't there), `uptime_s`, `load` (1-minute load average), from PCP's pmproxy on the NAS (`NAS_URL`, default `http://workbench-database:44322`, `/pmapi/fetch`). `mac`: `lmstudio` (LM Studio answered: its REST, `/api/v0/models` at `LMSTUDIO_URL`, or, when that's unset, at BASE_URL's host if BASE_URL ends in `/v1` (empty or another kind of BASE_URL: no REST call); or `lms ps --json` over ssh. So `lmstudio: true, model: null` is "nothing loaded"), `model` `{id, key, name, state, queued, context}` or null (nothing loaded, or nobody to ask): `state` is LM Studio's own (`idle`, `generating`, …) from `lms ps --json` over ssh, or `loaded` when only the REST answered; `gpu` `{percent, memory}` (the median of five readings of ioreg's `Device Utilization %` over 2 s, as a single one jumps to 99 now and then while idle; `memory` the bytes the GPU has in use) and `memory` `{used, total}` (bytes; `hw.memsize`, used from `memory_pressure`'s free percentage), both null without the ssh call (`MAC_SSH`, default `macmini`, an ssh host alias, never one starting with `-`: BatchMode, 5 s to connect, 15 s in all; empty: the REST only; with neither there's no `mac` card). The Mac is up when either answers. `APPY_LAB_HOSTS=0` turns both off, `NAS_URL=` the NAS. Read-only: nothing is changed on either machine (`memory_pressure` only ever with `-Q`, its query mode). |
| `GET /api/tablet/hub/wait?since=<v>` | `{"v": n}` once the hub's `v` passes `since` (a new chat line, Appy's state, a card's value), or after 25 s. |
| `GET /api/tablet/hub/ui?since=<seq>&boot=<boot>` | Appy on the board, the overlay's twin (`lab_hub.UiFeed`): `{boot, seq, reset, messages}`, where `messages` are exactly what the overlay is sent ("Backend → UI"), once `seq` passes `since` or after 25 s. A board that doesn't know this `boot` (it just loaded, or Appy restarted), or fell more than 300 messages behind, gets `reset: true`: the last 60 chat messages (`transcript`, `response`, `note`, the memory and desk pills and errors; each with `_at`, its "HH:MM"), then what a newly connected overlay is told (`UiBridge.replay`). |
| `POST /api/tablet/hub/ui` `{type, ...}` | A click on the board, sent as the overlay would ("UI → backend": `user_text`, `set_effort`, `compact`, `memory_*`, `desk_*`, `usage_card_closed`); handled by `UiBridge.handle`. `{"ok": true}`; any other `type` is 400. |
| `GET /api/tablet/hub/desk?slug=<slug>&part=<part>` | A project as the desk card would show it (`widget: "desk"`'s fields, `view: "project"`), for the board's PROJECTS card, which opens it in place; it isn't sent to any UI. 404 for no such project, 400 without `slug`, 502 when the desk can't be reached. |
| `POST /api/tablet/hub/dummy` `{action: "wake"}` | **Wakes Dummy up: it moves the arm** (his outlets on, his app, Live on, the start pose, a stretch: `Robots.wake_for_hub`, the same wake-up as `dummy_power(on=true)`, its outcome said like the tool's). Only with `APPY_HUB_WAKE=1` (404 otherwise): the board has no button for it until Tudor decides it should. 202 `{"ok": true}` at once; it runs on its own thread, and the snapshot's `dummy` card shows `waking: true` until it's done, then `error` (`{text, at}`, or null when it worked; nothing is said or shown when he was already awake). 400 for another `action`; 409 while it's waking, or while a voice wake-up or bedtime runs. After 4 min the card stops saying `waking` and a new tap is let through; Dummy's own lock still allows one wake-up at a time, and the older one no longer touches the card. Like every `/api/tablet/*` route, **any paired device can call it** (the hub, the workbench tablet, anything paired with a code), not only the Lab Hub. |
| `GET /api/tablet/hub/drops/<id>` | A drop's content. The snapshot's `drops` card is `{items: [{id, kind, type, caption, from, at, seq, group, w?, h?}]}`: what Appy has put on the tablet (its SHOWN list, `ShownStore.shown()`), most recently shown first, at most 20. `kind` is the store's (`look`, `whiteboard`, `text`); `type` is `image`, `code` (a text that is only code blocks) or `text`; `from` is `workstation` (a `look`), `whiteboard` (a capture) or `appy` (a text he wrote); `at` is when it was shown (epoch s); `seq` goes up each time anything is shown or shown again (Appy doesn't know what the board has opened: the board compares `seq` with its own mark); `group` ties a whiteboard capture's photo, text and diagrams together (or null); `w`, `h` for images. The route answers an image drop with its JPEG, a text with `{id, type, caption, blocks}` (Markdown blocks as on the tablet, a drawn diagram as `{t: "img", file, w, h}`) plus `text` (the code) for a `code` drop, and `/drops/<id>/<file>` with a diagram's PNG. Only items on the SHOWN list: a screenshot kept without being shown is 404, like any other id. |
| `POST /api/tablet/hub/switch` `{name, on}` | The strip panel: flip a power strip outlet, or `led`. 202 `{"ok": true}` at once; the switch runs on its own thread, and the snapshot's `strip` card (`{can_switch, switching: {name: on}, error: {name, text, at} \| null}`) shows it until it's done, then HOME is read again. 400 for an unknown name or a non-bool `on`, 409 while that one is still switching, 404 without a strip. |

## Claude Code endpoint (HTTP, 127.0.0.1:8004)

`claude_server.py`, for `bin/appy-hook` (README, "Claude Code"). Loopback only: a non-loopback
peer, a `Host` that isn't an IP address or `localhost`, or any `Origin` is 403; anything but POST
405; a body that isn't `application/json` 415, bigger than 64 KB 413, not a JSON object 400.
`APPY_CLAUDE_PORT` moves it.

| Request | Response |
|---------|----------|
| `POST /api/claude/event` `{hook_event_name, session_id, cwd?, source?, reason?, notification_type?, agent_id?, entrypoint?, claude_pid?}` | `{"ok": true}`; 400 without `session_id` / `hook_event_name`. `appy-hook event` sends only these fields of a hook's payload; `agent_id` is set when the hook fired inside a subagent; `entrypoint` is `CLAUDE_CODE_ENTRYPOINT` (`sdk-…` sessions are ignored); `claude_pid` is the `claude` process above the hook (int or null). `PostToolUse` comes on every tool call: it only moves a waiting session on. |
| `POST /api/claude/usage` `{rate_limits: {five_hour?, seven_day?: {used_percentage, resets_at}}, session_id?}` | `{"ok": true}`; 400 when `rate_limits` isn't an object. Out-of-order readings are ignored (usage only rises inside a window). |

## Panel pill bridge (HTTP, 127.0.0.1:8002)

Served by the overlay (`appy-ui/src/net/pill_bridge.rs`) for the Plasma applet.

The POST routes need an `X-Appy-Pill: 1` header and answer `{"ok": false}` without it, so a web page can't use them (a cross-origin request with a custom header needs a CORS preflight, which the bridge never approves).

| Request        | Response |
|----------------|----------|
| `GET /state`   | `{"state": …, "expression": …, "msg_count": n, "minimized": bool, "auto_approve": bool \| null}`; the pill polls this every 200ms. `auto_approve` is null until the backend sends `memory_settings` (or with memory off), which hides the pill's toggle |
| `POST /toggle` | Show/hide the overlay. `{"ok": true}` |
| `POST /quit`   | Quit the overlay. `{"ok": true}` |
| `POST /auto-approve` | Flip auto-approve (sends `memory_auto_approve` with the opposite of the current setting; nothing while it's unknown). `{"ok": true}` |

## Dummy's /appy API (Appy as the client)

The API is Dummy's (`docs/APPY.md` in RobotArmControl; `robots/link.py` here). Appy calls it on
`DUMMY_URL`, never opening Dummy's WebSocket.

| Request | What Appy uses of it |
|---------|----------------------|
| `GET /appy/state` | `live`, `awake`, `limp`, `busy`, `moving`, `held`, `arm`, and `talk_intents`: the `/appy/say` intents Dummy takes as talk, never as orders (`["appy_tease", "appy_praise", "appy_about"]`). Read whenever his state is, and once each time the event pump finds him up (again after he restarts or comes back). No field, or not a list: none. Appy sends `appy_about` only when it is listed (an older Dummy acts on a command phrase in it); digs and praise go either way. |
| `POST /appy/say {text, need_wake, intent}` | `intent`: `tudor_asked` (Tudor's request, the default), `appy_own` (Appy's own gesture order), `appy_tease`, `appy_praise`, `appy_about` (Appy's lines about him, `robots/banter.py`). The answer's `id` and `pending`: a job whose `done` event Appy reports. Tudor's praise, thanks and scolding go as `tudor_asked` but aren't jobs: no busy refusal, no report. |
| `GET /appy/events?since&mode&wait` | The long poll (`done`, `report`, `heard`, `live`); it also tells Dummy Appy is there, and in which mode. |
| `POST /appy/stop`, `/appy/wake`, `/appy/sleep`, `/appy/presence`, `/appy/talking` | Stop, wake-up and bedtime, where Tudor is, and whether Appy is talking (Dummy's ear ignores him then). |
