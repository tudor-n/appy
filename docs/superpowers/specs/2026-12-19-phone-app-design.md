# Appy on the phone, v1: photos (design)

Brainstormed with Tudor on 2026-12-19. **Tudor** marks what he said or decided; everything else is
**my call** and can be corrected.

## Why

Tudor wants to send Appy things from his phone (**Tudor**): a photo of the whiteboard to be read
and filed, or a photo of anything else with a line of text or speech to go with it ("how do you
think the fifi project is coming along?"). Today the whiteboard can only be captured by turning
Dummy's camera to it by hand, and Appy can only see what's on the laptop screen. The whiteboard
result should also be viewable on the laptop, not only on the tablet (**Tudor**).

## Goals (v1)

1. **A native Android app** (**Tudor**: Kotlin, not a web app or a bot) for his Samsung Galaxy A36
   (`tudors-a36`, already on the tailnet).
2. **Two camera modes (my call, agreed):** *Whiteboard* (the photo goes through the existing
   whiteboard reader: read, filed on the desk, shown on the tablet) and *Photo* (Appy looks at it
   and answers).
3. **Words with the photo (Tudor):** typed, or spoken and transcribed. In Photo mode the words are
   the turn ("how's fifi coming along?"); without words Appy just reacts to the photo.
4. **Two toggles (Tudor):** 🎤 *hearing* (a hold-to-talk mic beside the text box; off = type only)
   and 🔊 *voice* (Appy's reply is also played in his Kokoro voice on the phone; off = text only).
   Each keeps its last setting (my call). They exist so he can test anywhere, any time.
5. **Replies on the phone (agreed):** the reply shows in the app as text. After a reply the box
   stays open so he can keep going, like a short chat around the photo; a new photo starts a
   fresh thread on the phone (agreed).
6. **A whiteboard card on the laptop overlay (Tudor's ask; the card is my call):** every whiteboard
   result, from the phone or from Dummy's camera, pops out as a card next to Appy, like the
   weather, desk and usage cards.
7. **Works at home and out of the house (agreed):** over Tailscale.
8. **Uploading photos, like AirDrop (Tudor, added 19 Dec):** pick one or more photos from the
   gallery, or Share → Appy from any app. *Save to laptop* puts the originals, at full quality,
   in a folder on the laptop. For a single photo, *Send to Appy* runs it through Whiteboard or
   Photo mode as if it had just been taken.
9. **Every photo is kept in a folder (Tudor):** everything the phone sends (camera shots and
   uploads) is saved in `~/Pictures/Appy/` on the laptop. Appy never deletes from it.

## Non-goals (v1)

- Talking to Appy from the phone without a photo, and filing tasks or projects from the phone
  (**Tudor**: later).
- Notifications (Claude Code "needs you", alarms, the printer), sharing anything but images
  into Appy (links, text, files), answering `appy-request` measurement checklists on the phone, today's desk tasks on the
  phone (ideas raised, left for later).
- Working when Appy isn't running on the laptop. The app says it can't reach him.
- Play Store distribution. The APK is installed by hand.
- iOS.

## Anti-goals (a failure even if it works)

- **The laptop talking to an empty room:** a reply to something sent from the phone is never
  spoken on the laptop (agreed).
- **Making things up:** the same rule as `look` and the whiteboard. Unreadable is said to be
  unreadable.
- **Reachable by anyone but Tudor:** the phone server never listens on the LAN or the internet,
  only on the tailnet, and only a paired phone gets past it.
- **A phone photo making Appy think Tudor is at his desk:** a phone turn is not presence.

## Constraints

- **Everything runs on the laptop** (brain in `main.py`), with Gemma 4 26B-A4B on the Mac mini
  doing all vision (vision design, 12 Dec). The phone is only a client.
- **The model's context:** 24,576 tokens, fixed system prompt (KV cache). Nothing new goes in the
  system prompt or the tool list. Images never enter the chat history; only descriptions do (as
  with `look`).
- **Ports:** 8001 overlay WebSocket, 8002 pill bridge, 8003 tablet, 8004 Claude hooks. The phone
  server takes **8005**.
- **Tailscale:** the laptop is `yeyeye` (100.105.113.82), the phone `tudors-a36`. Traffic inside
  the tailnet is already encrypted by WireGuard.
- **Android toolchain:** the laptop has Java 25 and Gradle (sdkman), but no Android SDK. The
  command-line SDK has to be installed (Android Studio is optional). The app builds with the
  Gradle wrapper from the command line.
- **Laptop GPU:** Whisper turbo is already loaded for the laptop mic. The phone's speech uses
  the same model instance, not a second one.
- Fixes go in code, not prompt wording (QA 9 Dec lesson).

## Approaches

- **A. A native Android app (Kotlin + Jetpack Compose). Picked by Tudor.** It has the camera
  preview inside the app (CameraX, full resolution, tap to focus), a reliable mic and audio
  playback. Notifications, sharing from other apps and talking to Appy (all left for later) come
  naturally to a native app. Cost: a new toolchain and a Kotlin codebase, and updates are a
  sideloaded APK.
- B. A web app served by Appy, added to the home screen. Rejected: weaker camera control in the
  browser (a lower-quality in-page preview, or a hop out to the camera app and back), awkward
  notifications later, and it isn't the Android app he asked for.
- C. A Telegram bot. Rejected: his photos and voice would go through Telegram's servers, and the
  toggles, the whiteboard mode and the project picker would turn into chat commands.

The laptop side is the same for every approach: a new `phone/` package in the brain.

---

## The app

**Where it lives (my call):** `phone-app/` in this repo, next to `appy-ui/` and `appy-pill/`.
Kotlin, Jetpack Compose, CameraX, OkHttp. Gradle wrapper. `minSdk` 29, `targetSdk` the current
one. Package `dev.tudor.appy`.

**Screens.**

```
FIRST RUN (pairing)              MAIN
┌───────────────────────┐        ┌───────────────────────┐
│  Appy                 │        │                       │
│                       │        │    camera preview     │
│  Address              │        │   (tap to focus)      │
│  [ yeyeye:8005      ] │        │                       │
│  Code                 │        ├───────────────────────┤
│  [ ______ ]           │        │ [Whiteboard]  Photo   │
│                       │        │ project: Fifi ▾       │ ← Whiteboard mode
│  Say "pair the phone" │        │ ┌─────────────────┐   │
│  to Appy for a code.  │        │ │ how's fifi…     │ 🎤│ ← Photo mode; 🎤 only
│        [ PAIR ]       │        │ └─────────────────┘   │   with hearing on
└───────────────────────┘        │      ( ◉ )      🎤 🔊 │ ← the two toggles
                                 ├───────────────────────┤
                                 │ ▣ you: how's fifi…    │ ← the thread
                                 │ Appy: The wiring's…   │
                                 └───────────────────────┘
```

- **Modes (my call):** Whiteboard shows a project picker (the desk's projects, plus General) and
  no text box: the photo is read and filed. Photo shows the text box. Both remember the last
  choice.
- **The shutter:** takes a still (CameraX `ImageCapture`, the main camera's default resolution),
  scales it so the long side is at most **3000 px**, JPEG q90 (about 1–2 MB), and sends it
  with the words, if any. The sent photo shows as a thumbnail at the top of the thread.
- **The thread:** his message, then Appy's reply ("reading the board…" while a whiteboard job
  runs, then the result). The text box stays under it so he can reply. A reply carries no new
  photo; it's a plain turn. A new shutter press clears the thread on the phone (Appy's own
  history keeps everything).
- **Hearing on:** a hold-to-talk 🎤 beside the text box. Releasing it sends the recording to the
  laptop to be transcribed. The text lands in the box (in about a second) to be fixed or sent.
  With an empty result: "Didn't catch that." Recording is 16 kHz mono 16-bit PCM WAV, at most 30
  s (my call: no decoding needed on the laptop; about 1 MB for 30 s).
- **Voice on:** each reply comes with Appy's voice, and the app plays it as it arrives. A new
  shutter press or 🔊 off stops it.
- **Can't reach Appy:** the message stays in the thread marked "not sent", with a tap to retry.
  The photo isn't lost (my call).
- **Permissions:** camera, microphone (asked the first time hearing is turned on), internet.
  Cleartext HTTP is allowed only for the tailnet address (network security config). It's
  encrypted by Tailscale underneath.
- **Settings:** the address, "unpair". Nothing else in v1.
- **Foreground only (my call):** the app polls for replies only while it's open. A reply that
  comes while it's closed shows the next time it's opened. No notifications in v1.

## Uploads (AirDrop-style)

- **In the app:** a gallery button beside the shutter opens Android's photo picker (several
  photos at once). The app is also a Share target for images (`ACTION_SEND` and
  `ACTION_SEND_MULTIPLE`, `image/*`). Either way a sheet asks: **Save to laptop** (all of them)
  or, for one photo, **Send to Appy** (it goes through the current mode, scaled like a camera
  shot).
- **Save to laptop** uploads each original file unchanged, one request per file, at most 25 MB
  each. The app shows "Saved 3 photos to the laptop" or which ones failed, with a retry.
- **On the laptop:** saved in `~/Pictures/Appy/` under their own (cleaned) file name, or a
  timestamp when there's none. A name that's taken gets " (2)", " (3)". Appy doesn't say
  anything and no turn runs (my call: it's a file transfer).
- **Camera shots too:** every photo sent in Whiteboard or Photo mode is also saved in
  `~/Pictures/Appy/`, as `YYYY-MM-DD HH.MM.SS.jpg` (Tudor: "saved in a folder so I can access
  them").

## The laptop side: `phone/`

**Server (my call).** `phone/server.py`: a stdlib `ThreadingHTTPServer` like `tablet/server.py`,
on port **8005**, started by `main.py`. It's **bound only to the laptop's Tailscale address**
(found from `tailscale ip -4` at start, overridable with `APPY_PHONE_HOST`; empty or not found =
the phone server is off, said once in the log). Never `0.0.0.0`.

**Pairing (my call).** "Pair the phone" → a 6-digit code, spoken and shown in the overlay, as
"pair the tablet" does today. Reuse `tablet/pairing.Pairing` with its own devices file
(`~/.local/share/appy/phone-devices.json`). The phone stores the token and sends it as
`Authorization: Bearer <token>` (not a cookie: it's an app). Every route but `/api/phone/pair`
needs it, the audio URL included. The `Host` may be the tailnet IP or the MagicDNS name
(`yeyeye`); anything else is refused, as the tablet refuses non-IP hosts (my call). The forced route for "pair the phone" sits next to the tablet's in `tablet_route`, or
in a `phone_route` beside it.

**API (JSON unless said; the builder may adjust names):**

| Route | In | Out |
|---|---|---|
| `POST /api/phone/pair` | `{code, name}` | `{token}` or 403 |
| `GET /api/phone/projects` | — | `[{slug, title}]` from `desk_client.projects()`, General first |
| `POST /api/phone/hear` | `audio/wav` body | `{text}` (empty when nothing was heard) |
| `POST /api/phone/send` | multipart: `photo` (JPEG, optional), `meta` JSON `{mode: "whiteboard"\|"photo"\|"text", project?, text?, voice: bool, thread}` | `{id}` at once |
| `GET /api/phone/wait?since=<n>` | — | long-poll (25 s like the tablet): `[{n, thread, kind: "reply"\|"status"\|"error", text, audio?: url}]` |
| `GET /api/phone/audio/<id>.wav` | — | the reply's Kokoro audio, kept for 10 min |
| `POST /api/phone/upload` | one file: its name and bytes | `{saved: "<file name>"}` |

Body cap: 8 MB for `send`, 2 MB for `hear`.

**Hearing.** `hear` decodes the WAV to float32 and calls the laptop ear's recogniser
(`hearing.Ear._recognize`, with its Whisper prompt and hotwords). That makes it the same model,
prompt and hotwords as the laptop mic. Whisper calls from the two threads are serialised with a
lock (the builder checks whether faster-whisper needs it). The hearing workaround
(`HEARING-WORKAROUND(respeaker)`) doesn't apply: the phone isn't the laptop mic.

**A phone turn.** `send` puts a new source, **`phone`**, on `main.py`'s `turn_queue`, carrying the
text, the photo (decoded), the mode, the voice flag and a reply handle for the phone's queue.
In the main loop:

- **Whiteboard mode:** it calls the whiteboard job with the phone's photo in place of the camera
  frames (`Whiteboard.process([frame])` → `deliver`, with a new entry point, e.g.
  `start_with(frame, project, reply_to)`). The phone gets a `status` "reading the board…" at once.
  The job's result line (`result_turn` / `problem_turn`, source `whiteboard`) runs as a turn
  answered to the phone, not spoken on the laptop. A phone capture **skips the "camera's still on
  the whiteboard" watch** (Dummy's camera never moved). Busy: "Still reading the last one" goes
  back to the phone. Filing, the tablet, "copy that" and the photo kept on disk work as today.
- **Photo mode:** the photo goes to Gemma in a side call (a phone version of `look.describe`:
  same limits, reasoning off, a prompt that says it's a photo Tudor took on his phone, not a
  screenshot). Then a turn runs with his words and the description together, e.g.
  `[Tudor sent a photo from his phone: <description>] how's fifi coming along?`. With no words,
  `[Tudor sent a photo from his phone: …]` alone, and Appy reacts. The description stays in the
  history (≤ ~120 words, like `look`), so follow-ups and "what did I send you?" at the laptop work.
  Naming a project attaches its spec through the existing `desk_attach`, unchanged.
  The photo is kept like `look`'s screenshots (`~/.local/share/appy/phone/`), so the builder can
  offer `show_on_tablet` with a new `last_phone` value. That's optional for v1.
- **Text mode (a reply in the thread):** an ordinary turn with his words.
- **Every phone turn:**
  - `agent.run_turn(..., speak_aloud=False)`. The laptop says nothing.
  - The reply (`agent.last_reply()`) goes to the phone's queue. If the voice flag is on, it's
    rendered with `Speaker.render` to a WAV (24 kHz mono) for the phone. That's one render of the
    whole reply (my call; streaming it sentence by sentence is later). The builder checks that
    rendering beside the speaker's own worker is safe, or serialises it.
  - It shows in the overlay's chat as usual, marked as from the phone. It's text only, with no
    sound and no "listening" state.
  - It **isn't presence:** no `presence.heard()`, and it isn't counted as "he's at his desk".
  - It **skips** the robots' router (a phone line never orders Dummy in v1) and the hearing
    workaround.
  - It gets **no screen hint** (`activity.hint`): what's in front on the laptop says nothing
    about where he is (my call).
  - It **counts as his turn** for self-started turns: a queued `phone` turn makes them wait
    (`self_started_waits`), and it sets `turn_times["user"]`.
  - **Every tool is allowed (Tudor),** exactly as on a typed turn: `act=True`, and
    `tools.turn_stamp` and `tools.forced_call` as usual. So "what's the weather" gets the
    weather, and "play some Radiohead" plays music on the laptop even when he's out. That's
    accepted, because it makes testing from anywhere easy. Dummy's tools stay callable by the
    model; only the router's direct orders are skipped (above).
- **Cards from tools** (weather, desk) still show on the overlay. On the phone, v1 shows only the
  reply text.

## The whiteboard card on the laptop

A new overlay widget kind, **`whiteboard`** (PROTOCOL.md, `appy-ui/src/card.rs`), sent whenever a
whiteboard job delivers, from the phone or Dummy's camera:

```
┌──────────────────────────────┐
│ ▣ Whiteboard · 19 Dec 14:02  │
│ ┌──────────────────────────┐ │
│ │   cleaned board photo    │ │
│ └──────────────────────────┘ │
│ Fifi wiring plan             │
│ 3 to-dos · 1 diagram         │
│ filed under Fifi             │
│ [ open ]   [ copy ]          │
└──────────────────────────────┘
```

- **Fields:** `title`, `photo` (a local path: the overlay runs on the same laptop), `todos`,
  `diagrams`, `project` (title or null), `unreadable` (count), `md` (the saved Markdown's path).
- **Sticky until clicked away (my call),** like a usage card he asked for: he asked for this
  result. It's replayed to an overlay that connects later.
- **`open`** opens the saved Markdown with the desktop's default app (`xdg-open`). **`copy`**
  does what "copy that" does. Clicking the photo opens it full size the same way.
- An unreadable board shows the photo and "couldn't read most of it", with no counts.

## Order of work (one PR each; version bumps follow `VERSION` / `WHATS_NEW.md`)

| PR | Version | What | Needs |
|---|---|---|---|
| 1 | jv4.6.0 | The `whiteboard` overlay card (useful on its own, for Dummy's camera captures) | — |
| 2 | jv4.6.1 | `phone/`: server on the tailnet, pairing, "pair the phone", `hear`, `send` (all three modes), `wait`, audio, the `phone` source in `main.py`, the whiteboard entry point | PR 1 |
| 3 | — | `phone-app/`: the Android app. First install by USB or wireless adb | PR 2; the Android SDK installed |

**Before PR 3 (my call):** Tudor's OK is asked at that point, not assumed, to install the Android
command-line SDK in `~/Android/Sdk` and accept its licences. Turning on wireless debugging on the
A36 for the first install is his hands-on step.

## Checking it

- **Python:** unit tests per PR, never a real camera, model, Tailscale or phone (fakes as in
  `tests/`). `tests/test_protocol.py` gets the `whiteboard` widget. The server's guard gets tests
  like the tablet's: no token → 401, wrong bind → off.
- **Rust:** a card test like the usage card's.
- **Android:** JVM unit tests for the API client, the thread state and the toggles' persistence.
  Camera and mic are checked by hand on the A36.
- **Live checks:** a real whiteboard photo from the phone (same pass bar as T1: reviewing the
  result is less work than typing it); "how's fifi coming along" with a photo, at home on Wi-Fi
  and on mobile data; hearing on and off; voice on and off; Appy stopped → "not sent" and retry.

## Left to the builder

- Exact API names and JSON shapes, and the multipart parsing (stdlib `email` parser or a small
  hand parser).
- The phone side call's prompt wording, within `look`'s rules.
- How the `phone` source carries its reply handle through `turn_queue` (tuples grow by one item
  today; a small dataclass may be cleaner).
- Whisper and Kokoro thread safety (lock or not).
- The Android project layout, the Compose structure, the icon (Appy's mascot from `appy-ui` is the
  obvious source).
- The overlay card's exact styling within `style.css`.
