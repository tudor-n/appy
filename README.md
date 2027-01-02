# Appy

A voice-first desktop assistant for KDE Plasma (Wayland). A small mascot lives on
your screen, listens, talks back, and can check the weather. Ask him to "lock in" and he
stays in terse focus mode until you tell him to relax.

```
 mic ─▶ hearing.py ─┐                                  ┌─▶ appy-ui   mascot + chat overlay (Rust, GTK4 layer-shell)
                    ├─▶ main.py / agent.py ─ ws:8001 ──┤
 typed text ────────┘     │        │                   └─  appy-pill  taskbar pill (Plasma QML) ─ http:8002 ─▶ appy-ui
                          ▼        ▼
                       LLM API   voice.py ─▶ speakers
```

- **Brain** (Python): `hearing.py` does voice detection (Silero), end-of-turn detection
  (Smart Turn) and speech-to-text (Cohere Transcribe 2, or faster-whisper). `agent.py` streams replies from any
  OpenAI-compatible server (LM Studio, Ollama, …) and runs tools from `tools.py`.
  `voice.py` speaks sentence by sentence with Kokoro, so speech starts before the
  reply finishes.
- **Body** (`appy-ui/`): a transparent overlay you can drag around. Hover the mascot to
  see the chat, double right-click to pin it open, double left-click to hide it.
- **Pill** (`appy-pill/`): a Plasma panel applet that shows Appy's state and
  toggles the overlay.

The messages between them are documented in [PROTOCOL.md](PROTOCOL.md).

## Running

```sh
# Brain
python -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env            # point BASE_URL/MODEL at your LLM server
$EDITOR prompt.txt              # system prompt (gitignored)
# kokoro-v1.0.onnx and voices-v1.0.bin go in the repo root (see kokoro-onnx docs)
# kokoro-onnx pulls in the CPU-only onnxruntime, which overwrites onnxruntime-gpu
# (same package folder). Put the GPU build back after every install:
.venv/bin/pip install --force-reinstall --no-deps onnxruntime-gpu
# The tablet's diagram renderer (Mermaid, drawn with the system Chrome; README "Tablet")
(cd tablet/mermaid && PUPPETEER_SKIP_DOWNLOAD=1 npm ci)
.venv/bin/python main.py

# Overlay
cd appy-ui && cargo run --release

# Panel pill (once; use -u instead of -i to update it, then restart plasmashell)
kpackagetool6 -t Plasma/Applet -i appy-pill
```

Or start both together with `bin/appy`: it rebuilds the overlay if needed, and Ctrl+C,
saying "quit", or quitting from the pill stops everything. Put it on your PATH with
`ln -s "$PWD/bin/appy" ~/.local/bin/appy`.

Each start first updates the checkout: on a clean `main` it fast-forwards to
`origin/main`, rebuilds the overlay if that changed (even with `--no-build`), and
reinstalls the panel pill if that changed (it switches over when plasmashell restarts).
On another branch, with uncommitted changes, offline, or diverged, it says why and
starts what's there. If `requirements.txt` changed it only prints the install command,
since a plain `pip install` puts the CPU-only onnxruntime back over the GPU one.
`appy --no-update` skips this; `appy --update` updates without starting.

The panel pill is always in the panel. While Appy is off it shows him asleep; clicking it
runs `~/.local/bin/appy --no-build` (so the symlink above is needed, and the overlay must
have been built once), logging to `~/.cache/appy/appy.log`. Appy pops out showing a
loading bar until he's ready; after that a click shows or hides him.

**Black or white** (`backdrop.py`): on a light window or wallpaper Appy turns dark, on a dark one light. When
you put him somewhere new, or the window under him changes (at most every 10 s), Spectacle takes a picture
in the background; only the brightness right around him is read, and the picture is deleted at once.
`APPY_BACKDROP=light` or `dark` says what's behind him instead, `0` turns it off. Or ask him: "dark mode",
"light mode" or "back to auto" (`set_colors`). He stays that way until you ask again, also after a restart
(`~/.local/share/appy/colors.json`, which wins over `APPY_BACKDROP`).

To work on the UI without the audio stack or an LLM, run `dev/mock_backend.py` instead
of `main.py`.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests -t .
cd appy-ui && cargo test
```

GitHub runs both on every PR, and the memory service's tests on the Mac's Python 3.9
(`.github/workflows/tests.yml`; its packages are in `requirements-ci.txt`: no GPU, mic or models).

## Version and startup

`VERSION` holds Appy's version (`jv4.4.0`; "jv" is Jarvis version, on purpose) and
`WHATS_NEW.md` a few lines per version for him to retell. Every release PR bumps both (a test
checks `WHATS_NEW.md` has the current version). The version goes into the system prompt, so he
always knows it. The overlay's header (glass mode) shows it too: `appy-ui` builds `VERSION` in, and
the launcher rebuilds the overlay when `VERSION` changes or the built overlay is older than its code.

Every start greets Tudor (`startup.py`), in focus mode too: one real thing from memory or the
desk, like the hellos. From the 3rd start of a day he sometimes teases him about the count; the
first start on a newer version he tells what's new, once. Both are kept in
`~/.local/share/appy/starts.json` (`{date, count, announced_version}`); the version counts as
told only once the greeting was actually said.

Only the checkout `~/.local/bin/appy` points into counts starts and announces versions, so
running a dev copy doesn't use up the news. `APPY_OWN_STARTS=1` / `0` overrides that, and
`APPY_STARTS_FILE` moves the state file (test runs). `dev/check_startup.py` checks the greeting
against the real model.

### A quick first word

The Mac reuses what it has read of a prompt up to the first difference. So what's the same at every
launch comes first (`prompt.txt`, the memory rules, then the tools), and what isn't (memory, note
index, version, projects) goes in a message of its own after the tools (`prompt_parts.py`,
`Agent.set_facts`), with the block below after the memory, so an old note doesn't win over it. A change to those costs a few seconds at most, where it used
to make the Mac read everything again. `APPY_FACTS_LAST=0` brings the old order back.

The Mac also keeps the fixed part in the model's cache (`appy_memory/warm.py`): Appy hands it over
after his own start-up read (never his memory), and it's sent again after a memory or loose-ends
pass, a model reload, or half an hour, only while nobody is talking to him. `APPY_WARM=0` in the
Mac's `.env` turns it off; `[warm]` lines in `service.log` say when it ran and how long it took.

Each launch prints and logs `[start] first word 1.2 s, fixed 1a2b3c4d, facts 5e6f7a8b`: a
fingerprint that changed since the last launch says why it was slow. Still slow: the first launch
after an update that changes the tools or `prompt.txt` (about 20 s, once), and a launch right as
the model is loading.

## What he knows about himself

`self_block.py` adds a short `[You, right now]` block to the prompt: the
places he runs, what he does without being asked, and that all of it is finished. It's built once
at start from what's switched on, so a part that's off isn't mentioned (`APPY_LAB_HUB`,
`APPY_TABLET`, the cameras running, `APPY_OPENERS`, `APPY_ALARMS`, the printer,
`APPY_CLAUDE_WATCH`; "a lite you takes over" once a board that hands over has asked for him, so
not on the very first run). The lite Appy builds his own from his own parts.

One line of `prompt.txt` has to be changed by hand, as it's gitignored: the one saying he has no
body or senses (it denies that he ever saw anything, though he has cameras and can look at the
screen). Replace that whole line with:

```
- You have no body: never claim a song is stuck in your head, that you're tired, cold or hungry, or that you smelled something. You do see through the lab's cameras and his screen, but only say you saw something when a tool or a note this turn told you.
```

He also knows where your last conversation ended (`last_time.py`): the last few lines of the newest log
you spoke in, if that was within a week, so "put that back" or "where were we?" works after a restart.
`APPY_LAST_TIME=0` leaves it out.

## Doing what he says

- **Short confirmations are said by code** (`quick_say.py`): "lamp on" gets "Lamp's on." as soon as it is,
  without asking the model for the words (about 1.7 s sooner). A failed action, a long one or two at once is
  still the model's to tell. `APPY_QUICK_SAY=0` turns it off.
- **"Let me look"** comes right away when he looks at your screen, and after 3.5 s when a song takes long to
  find. `APPY_MEANWHILE=0` turns it off.
- **A claim with nothing behind it is done over** (`claims.py`): "I've added it" with no action behind it
  makes him take the turn again, this time with the action. `APPY_CLAIM_REDO=0` only logs it.

## Spoken reminders

`alarms.py`: every 30 s Appy reads the desk's agenda and says the items whose `remind` time has
come (a reminder, or a task with a remind time; a date-only one is due from 09:00), while Tudor
is in the room, in banter and in focus mode (one short line there). While he's out they wait,
and are said together when he's back. An alarm turn is never dropped as stale: it waits behind
his turn, and runs talk-only (no tool calls in that turn; his "push it to 4" after it works as
usual). Each fires once per remind time (kept in `~/.local/share/appy/alarms.json`), counted only
once it was actually said: an LLM error, or quitting first, brings it back. Pushing a reminder
makes it fire again at its new time. The first run ever takes reminders more than an hour old as
already told. `APPY_ALARMS=0` turns them off.
`dev/check_alarms.py` checks what the model says.

## Session logs and compaction

Each run writes a JSONL log of the conversation to `~/.local/share/appy/logs/<session>.jsonl`
(override with `APPY_LOG_DIR`). When a run's context passes `COMPACT_AT` tokens (default 16000),
older turns are folded into a summary between turns and the UI shows "compacting…".
`CONTEXT_TOKENS` (default 24576) must match the context length the model is loaded with in
LM Studio: the Mac's `~/start-mind.sh`, and the model's saved default in
`~/.lmstudio/.internal/user-concrete-model-default-config/` (used when LM Studio loads it on
demand, e.g. after a crash; without it that load gets 8192).
The older part is folded into a summary while you're quiet (`Agent.shorten_when_quiet`: after 20 s,
from about 14k tokens), in a request that's dropped the moment a turn starts, so you don't wait for it.
Only a talk close to the model's limit (about 18k) is still shortened while you wait.
`APPY_QUIET_COMPACT=0` always does it between turns, as the lite Appy does.

**How he did each week:** `.venv/bin/python dev/weekly.py` counts it from these logs: how long you waited,
claims with nothing behind them, failed actions, how often he spoke up by himself and how often you answered,
goodbyes and hellos. It prints no words of the conversations.

**"That was a bug"** (also "log that as a bug", with or without what went wrong: `bug_report.py`) keeps
the last ten minutes of the log, the version and the mode in `~/.local/share/appy/bugs/`, readable only by
you, with a replay case started from your last request. Fill in what should have happened and
`dev/replay.py` tries it again on the real model.

Set `APPY_DUMP_COMPACTION=1` to also write each compaction's exact prompt and the summary that
came back to `<session>.compaction-N.txt` next to the log; `COMPACT_AT=7000` makes it happen
sooner when testing (keep it above the ~5k-token system prompt + tools, or every turn compacts).

## Music (Spotify, Riff)

Appy is a DJ: "play Karma Police", "put on some Radiohead", "play my gym playlist", "play my
liked songs", "queue Paranoid Android", "skip", "pause", "turn it up", "what's playing?".

- **Playing by name** goes to Appy's own background player,
  [spotifyd](https://github.com/Spotifyd/spotifyd), which shows up in Spotify as the device
  **Appy**. It starts with Appy and stops when he quits. (Riff, the GTK Spotify client,
  can't be told to play a specific song.) Your own songs, playlists and saved albums come before
  Spotify's search, and a live version or remix only plays if you ask for one or there's no other.
- **Pause, skip, volume and "what's playing"** go over MPRIS to whichever player is
  playing: Appy's, or [Riff](https://flathub.org/apps/dev.diegovsky.Riff) when you've put
  something on yourself. To move Appy's music into Riff, pick "This Device" in Riff's
  Device Selector (Preferences > Experimental Features).
- **Playlists**: "make me a heavy playlist" (25 songs from your library for the vibe,
  private, named by Appy unless you name it, description `Made by Appy`), "save this as a
  playlist" (what played this session on Appy's own player, in order, each song once: he
  doesn't see what you play in Riff), "add this to my gym playlist", "remove this from gym".
  Removing from one of your own playlists asks first, and only your answer in your next
  message counts; Appy's own (`Made by Appy`) he edits freely. Playlists other people made
  can't be changed. "Add this to my shopping list" or "...to my notes" is left to Appy to
  understand, not taken for a playlist. A new playlist never gets the name of one you
  already have: Appy asks whether to add the song to that one instead.
- **Auto-DJ**: after a single song ("play Karma Police") or a vibe ("play something
  heavy", "put on something chill", "play music for soldering at 2 am") Appy keeps playing
  by himself, songs from your library in that vibe, two always lined up. He stops adding
  songs when you play a playlist, album, artist or your liked songs, after 30 minutes
  paused, or when the music moves to Riff; a song on repeat gets no new ones after it.
  "queue X" still plays next, ahead of his picks.
- **Appy Radio** is the private playlist Appy plays from when he picks the songs himself,
  named `Appy Radio` with the description `Made by Appy`. He keeps two songs lined up after
  the one playing, so the "next" button always has something. Delete or rename it in Spotify
  whenever you like: he makes a new one the next time he looks (at most every 10 minutes).
- **Vibes**: "play something chill" or "something heavy" picks songs from your library by
  the artists' tags (heavy, chill, smooth, focus, ...), which Appy's local model writes once
  per artist. Free-form asks ("music for soldering at 2 am") are mapped to those tags.
- **Misheard names**: the microphone turns "Heart-Shaped Box" into "heart shaped bucks".
  When what Appy heard is a close match for a song or artist in your library and Spotify's
  own search isn't sure, he plays the library one. Names that aren't in your library go to
  Spotify's search unchanged. The same goes for a "vibe" that is really a misheard name
  ("play some plenty" plays Plini).
- **Repeat**: "put this on repeat" loops the song, "repeat the playlist" loops the
  playlist or album, "stop repeating" turns it off. Each shows the music card, with a small
  loop mark while the song repeats.
- **Not liking something**: "I don't like this song", "never play this again" or "I don't
  like this artist" saves it to your music note, skips it, and shows a chip with **Undo**.
  Appy only does this when you say it outright, and acts on whatever the active player
  plays (so with Riff playing, it's Riff's song; on Appy's own player, what Spotify says
  is playing there).
- **Discovery**: up to a fifth of a playlist Appy makes is new to you: the local model
  suggests songs in the same vein, Spotify checks they exist, and anything you already have
  or dislike is dropped. This takes seconds, so the playlist is made straight away from
  your own songs and the new ones are swapped in in the background, about half a minute
  later. The auto-DJ does the same: once it has found some, one song in every five it lines
  up is new to you.
- **Spotify's rate limits**: when Spotify says "too many requests" (it once asked for
  almost 16 hours, for playlists only), Appy stops calling that part of Spotify (playlists,
  search or playback) until the time it gave, also across restarts
  (`~/.cache/appy/spotify_limits.json`), says when it ends ("until about 09:40"), and
  leaves Appy Radio and your library index as they are until then.

The music note: Appy keeps a `music` note in [long-term memory](#long-term-memory). Lines
like `- Heavy: Owl Nest and Megadeth` (a vibe, then the artists you want more of) tilt
the picks, and dislikes are written in this form, one per song or artist:

```
- Dislike: Tudor doesn't like "Paranoid Android" by "Radiohead".
- Dislike: Tudor doesn't like "Sorority Noise".
```

Appy makes the note the first time he needs it. Disliked songs and artists are never
picked. To take a dislike back, tap **Undo** on the chip right after, or ask Appy to forget
it ("forget that I dislike Radiohead"); the memory review panel only shows what the
consolidator proposes, so dislikes aren't edited there.

Appy keeps an index of your library (liked songs, your playlists' songs, top artists)
and the artist tags in `~/.cache/appy/library.json` and `~/.cache/appy/artist_tags.json`.
A background check every couple of minutes keeps them fresh: the index is rebuilt when
it's missing, older than a day, or Appy has just changed a playlist, new artists get
tagged, and the music note is read again every 10 minutes. When Spotify, the model or the
Mac is down at start, he tries again later (less often the longer it stays down), so
deleting the files is safe. Playlists someone else made can't be read, so their songs
aren't in the index.

Setup, once:

1. Install spotifyd: download `spotifyd-linux-x86_64-full.tar.gz` and its `.sha512` from
   the [latest release](https://github.com/Spotifyd/spotifyd/releases), check it with
   `sha512sum -c`, and put the `spotifyd` binary at `~/.local/bin/spotifyd`.
2. At [developer.spotify.com/dashboard](https://developer.spotify.com/dashboard), create an
   app (any name; tick "Web API") with the redirect URI `http://127.0.0.1:8898/callback`.
   Put its client ID in `.env` as `SPOTIFY_CLIENT_ID` (no secret needed).
3. Run `appy spotify-login` and approve twice in the browser: once for search and playing
   (saved to `~/.config/appy/spotify.json`), once for the background player (saved in
   `~/.cache/appy/spotifyd/`).

Making and editing playlists needs extra Spotify permissions. Without them Appy says
"I need one more Spotify permission: run appy spotify-login."; run it again and it only
repeats the Web API approval in the browser (the background player stays logged in).

Spotify-made playlists (Discover Weekly, Daily Mixes, ...) can't be played: Spotify doesn't
give new apps access to them.

The music goes down to a quarter as loud while you talk to Appy and while he answers, and comes
back up after. On this computer Appy's own player fades; Riff, and the lite Appy on the board, change
in one step. Without echo cancelling (`APPY_ECHO_CANCEL`) it goes nearly silent while you talk, or
the mic would hear it over you. Add these
to `prompt.txt` (it's gitignored, so it isn't in the repo):

```
Music: for anything about music use play_music, music_control, music_playlist or music_dislike. Say what actually started, from the tool result, in one short sentence. Never read out links or IDs. Never say you played, skipped, paused or changed the music unless you called the tool for it this turn; if Tudor says you got it wrong, call play_music again. Moods and genres ("something heavy", "chill music") are play_music kind vibe. After making a playlist, offer to play it. To remove a song from one of his own playlists, call music_playlist remove again with confirm true only after Tudor says yes. When a tool returns ask, ask Tudor exactly that. When a music tool returns an error, tell Tudor that reason plainly, without adding advice it didn't give. "I don't like this" is music_dislike; never guess what's playing or what he dislikes.
```

While the mic can hear the speakers, music leaks into what Appy hears. A temporary
workaround (stricter rules while music plays, `APPY_MIC_HEARS_MUSIC=1`) is described in
[docs/hearing-workaround.md](docs/hearing-workaround.md). It's off while the ReSpeaker cancels
the music (below).

## Hearing

Appy is the one ear for himself and the robots: each line is transcribed once and sent to whoever
it's for (see "Robots"). Design: `docs/superpowers/specs/2026-12-23-one-ear-design.md`.

What turns speech into words is in `asr.py`: Cohere Transcribe 2, on the graphics card (about 4.7 GB), or
Whisper with `APPY_ASR=whisper` and when Cohere can't load. Cohere is leaned towards the words it will hear
here: Appy's, Dummy's and Fifi's names, his commands, the desk's projects and the music library's artists.
`dev/my_words.py` records you reading 36 lines and scores both on them; "Whisper" below is whichever runs.

**Which mic.** `MIC_DEVICE` if it's set and plugged in, else the ReSpeaker XVF3800 (the lab's mic
array), else a Bluetooth mic, else the system default. Unplug the one in use and Appy moves to the
next; plug the ReSpeaker (or `MIC_DEVICE`) back in and he returns to it. A mic that's plugged in but
sends nothing for 5 s is opened again. If Whisper fails three times in a row, Appy counts as not
hearing until it works again, so Dummy's own mic takes over. The ReSpeaker records two
channels that carry different audio, so Whisper gets one of them: `MIC_CHANNEL`, 1
(right, the default: it keeps your words much better over music) or 0.

**Talking over him** (`APPY_ECHO_CANCEL`). The ReSpeaker can take out of what it hears only what
it's given to play, and only if it gets it before the speakers' sound reaches it:

- `off` (default): nothing is cancelled, and Appy doesn't listen while he talks;
- `copy`: the speakers stay on the PC, by cable (not Bluetooth: its delay changes). Everything plays
  into an output called `appy_speakers`, which feeds the ReSpeaker (`APPY_ECHO_LATENCY_MS`, default
  20) and, 20 ms later, the speakers. They play in mono, as the board has one channel to compare
  with; `APPY_ECHO_STEREO=1` keeps stereo and cancels less. Pick other speakers in the system
  settings and Appy moves over to them;
- `board`: the speakers are on the ReSpeaker's own jack, which is made the default output (16 kHz
  sound only; not tried yet).

It starts working 25 s after a start or a change of speakers. Then Appy keeps listening as he talks.
A line that only repeats what he's saying is dropped, and so is one that by its sound is only what the
speakers play, whatever Whisper made of it (`whose.py` compares the mic with a recording of what's
played; `APPY_WHOSE=0` turns that off). When the sound can't say, the words decide, except
that a line with no sign of anybody else in it is his while he talks (the log says `nobody else in that`,
and `[whose] not sure` gives the numbers). Say it again if it was you. A "stop" among his words still
goes out, whatever it sounds like.

**While he talks, only stop words count** (`APPY_TALK_OVER=stop`, the default): "stop", "wait", "hold
up", "shut up", "never mind" and the like, also within a longer line. He falls silent once the word has
been understood: usually about a second later, two or three when his own voice leaves no gap after it.
Anything else said over him is thrown away (the log says `over me, and no stop word`), so say it once
he's quiet; an answer that only runs into the end of his voice still counts. His own voice passed for
yours too often, and then he answered himself, over and over. The robots' stops work as always.

With `APPY_TALK_OVER=all` you can talk over him with anything, and he falls silent (`talked_over.py`)
once the ear is sure it's you:

- something for him: the rest of his reply is dropped, and he answers that instead. He knows how far he
  got, and a reminder or printer news he hadn't got out yet comes again;
- only "stop", "shh", "that's enough" or the like: he's quiet, and the music plays on. Say it again to
  stop the music. The robots stop at the first one, as always. "Be quiet" and "shut up" also mean no
  remarks for an hour, and news he was hushed in waits five minutes. "Never mind" right after you've
  talked over him takes that line back too;
- noise, a lyric, or a line for a robot: he goes on from where he was. So he does when nothing comes of
  it within 4 s.

`APPY_FALL_SILENT=0` turns it off: he finishes first, and takes your line next. You don't need
to say his name over music then, except in those first 25 s (`APPY_MUSIC_NEEDS_NAME=1` keeps that rule). If the ReSpeaker goes, or its output is muted (Appy doesn't unmute it), it all goes
back by itself; the log's `[echo]` lines say how it is. Meanwhile the ReSpeaker also gets a setting that
lets more of your voice through while the speakers play (`APPY_ECHO_TWO_VOICES`, default 13, `off`
leaves it alone; USB access as for the ring, below). It isn't saved on the board, and quitting puts the
old value back; after a hard kill it stays until the ReSpeaker is unplugged. `dev/echo_test.py` shows what Whisper hears
over a song with and without it.

Quitting undoes it. If Appy is killed hard, in `board` mode the ReSpeaker stays the default output
(`pactl set-default-sink <your speakers>` puts it back), and in `copy` mode sound keeps going through
`appy_speakers` until Appy next starts (with any setting), or you log in again.

**The ring.** The ReSpeaker's 12 LEDs stay dim white while Appy runs, and the 3 towards whoever is
talking are bright (a voice only: typing and knocks don't light them). He leaves the ring dim when
he quits. Appy saves nothing on the board; the solid
dim white was saved on this board by hand with Seeed's `xvf_host.py` (`LED_EFFECT --values 5`,
`LED_RING_COLOR --values` with 0x606060 twelve times, `SAVE_CONFIGURATION --values 1`), so it's
there with Appy closed too.
`APPY_RING=off` leaves it alone. It needs USB access to the board (`pyusb`, in `requirements.txt`),
given by a udev rule in `/etc/udev/rules.d/99-respeaker.rules`:

```
SUBSYSTEM=="usb", ATTR{idVendor}=="2886", ATTR{idProduct}=="001a", MODE="0660", GROUP="plugdev"
```

Apply it with `sudo udevadm control --reload`, then replug the board.

## Lab power strip

Appy can switch the outlets of the lab's Nedis power strip and read its power meter, over the
local network only (no Tuya cloud). The strip itself is handled by a separate project,
`~/nedis-strip` (its README has the outlet map and the "never re-pair" warning); Appy runs that
project's CLI (`strip --json ...`, see `power_strip.py`) rather than importing it, so its
dependencies stay out of this venv.

`.env`: `POWER_STRIP_CMD=~/nedis-strip/.venv/bin/strip`. Empty turns the tools off. At startup
Appy reads the outlet names from `~/nedis-strip/config.toml` and gives the model two tools,
`power_strip_status` and `power_strip_switch`. Renaming an outlet there takes effect at the next
start. If the strip is unreachable, the tool result says why (connection busy, IP changed, offline).

## Lab LED strip

The Calex LED strip in the lab (RGB + warm/cold white, one colour for the whole strip) goes
through the same CLI (`strip --json light ...`, see `led_strip.py`), so it needs no extra `.env`
line: the tools are on when `POWER_STRIP_CMD` is set and `~/nedis-strip/config.toml` has a
`[light]` section. Two tools: `led_strip_status`, and `led_strip_set` with optional `on`, `white`
(warm, soft, neutral, cool, pure), `color` (a name or hex code), `brightness` (1-100 %) and
`change` (warmer, cooler, dimmer, brighter: one tint or 10 % from the state the strip reports).
A plain "turn the LEDs on" gives pure white at full brightness (`default_white` in that
config.toml); a colour, tint or brightness on its own keeps the rest.
`dev/check_led_strip_tools.py` checks live that the model picks the right settings.

## Robots

Dummy (the arm on the workbench, repo RobotArmControl) and Fifi (the desk robot on the WiFi, repo
fifi), through their `/appy` API: plain HTTP, never a page of theirs, so
"a STOP button is on screen" stays true for them (Dummy: `docs/APPY.md`). Design:
`docs/superpowers/specs/2026-12-12-robots-design.md`. Code: `robots/`.

- **Waking up and bedtime.** "Wake up Dummy" switches on the strip's `usb` and `dummy` outlets,
  waits for the arm, opens the DUMMY app, then Live on, the start pose and a stretch. "Put Dummy to
  bed" parks him, waits until he's limp, closes the app and switches his outlet off; power is
  never cut from an arm holding itself up (the power strip tool refuses it too). A wake whose
  arm never shows up (ESP32 unplugged) switches his outlet back off: nothing drove the motors.
  With his app closed nobody can see whether he's limp, so bedtime cuts the power only on
  Tudor's word (`dummy_power` with `tudor_says_parked`).
- **Live is the gate.** Appy drives Dummy only while Live is on; switching it off by hand locks
  Appy out. Only the wake-up turns it on.
- **Banter: Appy routes.** Everything said goes through Appy; he passes requests on with the
  `dummy` tool (forced in code for clear ones: `robots/intents.py`), and says how it went when
  Dummy's job finishes (a talk-only "robot" turn). Picks he asks for need no "yes".
- **Focus: everyone answers to their own name.** "Dummy, ..." goes straight to Dummy's own
  matcher, "fifi, ..." to fifi, "Appy, ..." to Appy, and a line naming nobody is ignored. A name
  counts among the first three words or as the last one ("skip it, Appy"); of two, the first wins,
  except in a stop: one that names both robots, or "everyone", stops them all. A pick you ask Dummy
  for starts at once here too, with no "say yes" (through his own ear, without the ReSpeaker, that's
  "Confirm picks" in his settings). If a line that named a robot comes back refused or failed because
  he can't do it, Appy says why in one ready-made sentence ("Dummy's Live is off."), no model call,
  the same reason at most every 30 s (`robots/refusals.py`).
- **No name needed just after.** Within 8 s of the last exchange a line is for whoever that was with:
  "yes please" after anything Appy says, "a bit more" after a line to Dummy (who takes only steps,
  again, undo, faster, slower and stop that way, and only within 15 s of his last step). Just "Appy"
  and he listens for 8 s; just "Dummy" and the next line gets the name put in front. Typed text is
  always Appy's, and in focus a spoken "quit" needs his name, unless it follows him.
- **Fifi.** "I put my water in Fifi", "I took the cola out": Appy notes it on her (`fifi_load`) and says
  so; in focus, with her name first or last, without a word unless it failed. It never moves her. "What's
  in Fifi?" and "how's her battery?" are asked of her at that moment; off, he gives the last % and when.
  By himself he says once that she's at 25 % or less, and at 10 % or less (in focus too), again only
  after she's been above 40 %; never while she drives or charges. 10 points up while she stands is the
  charger. Her card is on the lab board, also with the workstation off (the lite Appy asks her then).
  Orders and her own voice come later.
- **Stop never waits for the model**: a named stop ("Dummy, stop") goes out at once and is
  nothing else; a bare "stop" stops the robots and still goes on as a line (it may be the music;
  in focus only right after an exchange with Appy). What you asked a robot for before the stop and is
  still waiting is dropped, in banter too, also when only Dummy heard the stop or it was his page's.
  So is a line for a robot that waited over 4 s behind a turn of Appy's. The log says so.
- **Two ears.** While the ReSpeaker is Appy's mic, Dummy's webcam mic (with a RobotArmControl that
  knows it) only acts on a stop and forwards nothing. Otherwise, while Appy is there, it forwards
  what it hears; a line both mics brought counts once, and what it hears while Appy talks is Appy
  (`robots/router.py`).
- **A fresh Appy never acts on what was heard before it started.** Dummy keeps his recent events
  (up to 300); a starting Appy skips them, apart from finished jobs (`done`), so lines said to the
  Appy before it aren't carried out again. When Dummy's app restarts while Appy runs, its new
  events are read from the start and Appy forgets the jobs sent to the old run (his ids start
  over; a wake-up sent once the old run had gone is the new run's and is still reported); a
  bedtime waiting on an old one leaves his power on, and a bedtime only ever ends on his own
  park's `done` (`relax`) (`robots/link.py`, `EventPump`).

`.env`: `DUMMY_URL` (default `http://127.0.0.1:8080`; empty: off; the tablet and the whiteboard
use it too), `DUMMY_APP_CMD`,
`DUMMY_CLOSE_CMD`, `FIFI_URL` (`http://fifi.local`; empty: she isn't set up).

**Chatty test mode** (`APPY_ROBOTS_CHATTY=1`, off by default): to watch Appy and Dummy interact
without waiting. Appy is invited to tease every 45 s (not 15 min), his own gesture orders come
every 60 s at most (not 30 min), no dig for 10 s after a Dummy report (not 2 min),
Dummy's reports get a line every 10 s (not 1 min), and the strip is read every 30 s so Dummy's idle
line comes after 90 s away from the bench (not an hour). Startup logs `[robots] chatty test mode on`,
and Appy says so when asked. Only the gaps change: stops, gestures-only orders of his own, the power
guard, Live and focus work exactly as without it (`tests/test_robots_chatty.py`). Every dig and
every compliment Appy says goes to Dummy, chatty or not: the gaps only decide whether Appy is invited
to tease, and Dummy's own brake (one comeback a minute) limits his reactions.
In chatty mode Appy also starts things himself: after 60-90 s of quiet (20-30 s at `max`; no line
either way, no turn, no job of Tudor's running), with Live on, in banter and Tudor not out, he opens a
spar with Dummy (a dig, a grudging compliment or, to a Dummy that takes plain talk, a dry remark),
one at a time; the log says `[robots] spar: Appy starts something with Dummy`. A rally report whose
roll misses is left unanswered in chatty mode (answered the plain way, the line never reached him),
so the next spar starts after the quiet spell (`tests/test_robots_spar.py`).

## 3D printer

The Bambu Lab A1 in the lab corner, over the local network only (MQTT over TLS on port 8883,
see `printer.py`; no Bambu cloud, and it works with the printer in cloud mode). Three `.env`
settings, all needed, or the printer stays off: `PRINTER_IP`, `PRINTER_SERIAL` and
`PRINTER_ACCESS_CODE` (the printer's LAN access code; Bambu Studio's saved config has it). The
code is never printed or logged.

- Two tools: `printer_status` (idle/printing/paused/finished/failed/off, the file, percent,
  minutes left, layer, error, light) and `printer_light` (its own light, on the print head).
  Read-only apart from that light.
- Printer news (`printer_news.py`): a print starting, finishing, pausing or failing is said on
  its own, anywhere in the lab, a few quiet seconds after any turn, never over him. A cancel he
  made himself says nothing. Out of the room, the news waits for the hello ("Also tell him:
  ..."); back with no hello, it's said on its own after 10 s. In focus, only a pause or a
  failure is said. The same pause again within 3 minutes of being told (it stopped again as you
  resumed it) waits: still paused 10 minutes after the first line, it's said once more.
- The corner remark follows it: a busy print gets its file, percent and time left (and maybe
  "what's it for?", once per print); idle or off, the corner is the whiteboard, with the light
  offered when the printer is on and its light off.
- What was said about each print is kept in `~/.local/share/appy/printer_told.json` (the last
  30 prints), so a restart doesn't bring old news back.

`dev/check_printer_tools.py` checks live that the model picks the right printer tool (and the
lamp stays the power strip's); `dev/check_presence.py` has the printer's lines.

## Desk

The desk is where Tudor's tasks, reminders and project notes live (each project has a spec, tasks,
a journal and notes), apart from long-term memory, which keeps facts about him and the ideas
behind his projects. It sits on the Mac next to memory, served by the same service, in its own git
repo at `DESK_DIR` (default `~/appy-desk`; set it in the Mac's `~/appy-memory/.env`). Every
change is a commit starting with `desk: ` that names the session. Appy gets two tools, `desk_add`
and `desk`, and the project list in its system prompt; a project's spec is attached to your
message when you name the project. Under each project in that list, `latest:` lines give its two
newest journal entries of the last 14 days, as they were when Appy started. "Read me the journal"
reads that part even when the model's call leaves it out. It needs `MEMORY_URL`.

The card is a panel on the overlay. Ask "show me Dummy's journal" or click a project row or tab
to open it, and say "close it" to close it. It stays open until asked (no timeout, and a click
outside doesn't close it). "Bring up the projects" shows the projects view. A project's spec is one list of
`Key: value` lines ("Dummy's wrist servo is an MG996R now" replaces the old wrist servo line
and notes the change in the journal). "Rename dummy tech to dummy" renames a
project (folder and titles, one commit, undoable; a name another project has is refused).
A new project's name drops a trailing "tech" or "project" ("Dummy tech" files under `dummy`,
"Green Tech" under `green`: rename it if that's wrong). Paste the lines in
`docs/desk-prompt.md` into your `prompt.txt` (they draw the memory-versus-desk line in Appy's
voice).

```sh
.venv/bin/python dev/migrate_specs.py --draft   # read the drafts it writes to ~/.cache/appy/migrate/
.venv/bin/python dev/migrate_specs.py --apply   # move specs out of memory notes into the desk
.venv/bin/python dev/check_desk.py 3            # live check that the model picks the right desk tool
```

**Loose ends** (4.4). Beside the consolidator, the Mac reads each project's notes and journal and
asks the model which lines are still open (a bug, "need to look into…", an idea not built yet,
with nothing later saying it was sorted), and, as a second question, which open tasks a later
line says are done. It keeps only lines that really are on the desk, plus every open task, in
`MEMORY_DIR/threads.json` (not in the desk repo, so Undo never meets a commit Tudor didn't make).
A pass runs when the desk changed, or every 3 hours, only while the laptop is idle. A third
question finds the settled lines: notes and journal lines that a later line shows as built, fixed
or replaced, each pair checked by a small call of its own. For the projects `appy` and `smart-board`, `WHATS_NEW.md` counts too: the launcher's
Appy sends it at start (`POST /desk/releases`), and the Mac keeps the newest version, whole.
The model reads its newest lines (up to 16,000 characters); a line an older one settled stays settled.
`GET /desk/threads` lists both (`threads`, `settled`); `POST /desk/threads/{id}` with `{"action": "asked"}` or
`"dismiss"` marks one. `APPY_THREADS=0` in the Mac's `.env` turns it off.

On the laptop they're one more opener kind ("loose_end", with the openers: `APPY_OPENERS=0` turns
them off too). Each is asked at most once every 3 days, not before the Mac has seen it for 2
days (only tasks due by today; reminders are the alarms' job), at the workbench Dummy's first,
as one question that could close it. His first answer within 3 minutes is read in code
(`loose_ends.py`): "drop it" dismisses it on the Mac (and a task gets a hint to remove it),
"done"/"fixed"/"sorted" (or a short yes, when the journal said it may be done) adds a hint to
tick the task off or note it in the journal if his words say so, and "not yet", "don't forget
it" or anything else leaves it open: it can come back after the 30 days an answered topic rests
(see "Openers").

```sh
git clone macmini:appy-desk /tmp/desk-copy
.venv/bin/python dev/check_threads.py /tmp/desk-copy 3   # live: what the pass finds
```

## Presence

Appy knows where Tudor is in the room (`presence/`, design in
`docs/superpowers/specs/2026-12-04-presence-design.md`):

- **The coding desk and the doorway:** the laptop's built-in camera.
- **The workbench:** the USB webcam Dummy also uses. While Dummy's server sends frames, Appy
  reads them from it (`/frame.jpg?raw=1`); otherwise Appy opens the camera itself.
- **Out of view (probably the printer/whiteboard corner):** deduced, since he's unseen but didn't
  go out the door. Appy says it that way, since anywhere the cameras can't see counts.
- **Out of the room:** last seen in the doorway, then unseen for 2 s (so the bye comes while he
  can still hear it).
- **Video calls:** quit Appy first. It lets go of the camera when another app opens it, but a
  call app that tried while Appy had it (Discord) doesn't try again.

A person detector (YOLO11n) finds bodies, even from behind. A face check (YuNet + SFace) tells
whether one is Tudor, and a tracker keeps that name while his back is turned. Strangers are
ignored.

**Hello and bye:** in banter mode Appy says hello every time he comes back into the room (the
first sighting after a start says nothing: the start greets him, see "Version and startup"). It says a short bye when he
walks out: a ready-made line (`presence/byes.py`) whose audio is made at startup, so it plays the
moment he steps through the door. Focus mode tracks but says nothing. Every turn's stamp
says where he is (`[10:32 PM · BANTER · at the workbench for 12 min]`). At most one bye per half hour, and
one hello after a trip of under 10 minutes; away longer, he's always greeted
(`APPY_GREET_EVERY_MIN`, 0 for every time).

**Remarks and the break nudge** (`presence/remarks.py`, banter only): when he settles at a new
place in the room (3 s), Appy says one line about it with offers that fit the spot, only of
what's off: at the desk the LED strip, music, today's tasks and opening one of his projects (by
name); at the workbench music, Dummy and the USB ports, the
soldering iron's power supply; at the corner (the printer) the lamp and
music (`presence/state.py` checks what's on, 3 s limit per part). Not where he arrives (the
hello is that line), once per place per hour, never within 5 s of a turn, and only with something in
it for you: an offer, a print, or tasks due today. Coming back to the
desk after 10+ s at the workbench or the corner gets its own line ("Back to the code, sir?"),
whatever the desk's hour says. After an hour in the room without a break, it tells him to take
one; leaving the room or saying so ("I'm taking a break", then "I'm back": the `take_break`
tool) resets the hour, and nothing is said while he's on a break. These quick timings came from
the live test and stayed (Tudor, v4.3.1: "it makes it feel quite alive"); `APPY_PRESENCE_CALM=1`
switches to the calmer ones from the design (settle a minute, the corner two, quiet a minute,
back at the desk after 10 min).

**When he doesn't answer:** each remark or "back" line in a row he says nothing to makes the next one
wait longer (10, 30, then 60 minutes), until he speaks. "Leave me alone", "not now", "I'm busy" and
the like: an hour with nothing but the break nudge and real news (printer, reminders, Claude).

**Openers** (`presence/openers.py`, `presence/topics.py`, 4.4; design in
`docs/superpowers/specs/2026-12-12-proactivity-design.md`): in banter mode, while the cameras
run, Appy starts conversations on his own. After a random quiet stretch (4-15 min at first,
growing x1.5-2.5 after each one; anything Tudor says starts it over) he brings up one real
thing, picked in code, taking turns between the kinds: a journal win or event ("remember
when..."), a journal or note line about a fix or change ("how's the hot glue holding up?"), an
idea of his own on a note or spec line, something from long-term memory, or what's on in the
room (with the usual offers). A thing brought up isn't brought up again for about 3 days, shared
with the greeting seeds (`~/.local/share/appy/greeting_seeds.json`). Once he answered it, it rests
for 30 days, in greetings too: his next turn came within 3 minutes and called no tool but the desk's
(a command isn't an answer, nor is a turn after another line of Appy's own). Settled lines (see
"Loose ends") aren't brought up, except as a "remember when". Any voice the ear hears breaks the
quiet (a call, a visitor), except while music plays: then only his turns do. Event lines can come in
any 30 s pause: the music stopped 10 min ago and stayed off, the first quiet moment after 21:00 and
after midnight, and Dummy or the USB ports on for an hour while he stays away from the workbench
(the strip is read every 5 min). Two of these lines unanswered (3 min each) and he says one dry
"I'll leave you to it" line, then none of them for an hour, or until Tudor speaks first. Remarks,
"back" lines, the break nudge, hellos and printer news don't count and are never silenced.
`APPY_OPENERS=0` turns openers and event lines off. The USB ports' things come from the strip: in
`~/nedis-strip/config.toml`, the `usb` outlet's location after a ":" (`location = "all USB ports
(one switch): Dummy's tablet charger and the magnifying glass light"`); offers then name them, and
the desk can offer the USB ports too. `dev/check_openers.py` checks what the model says.

**Setup** (once; quit Appy first): `appy --setup-presence`. It downloads the models into
`~/.local/share/appy/models/`, then you drag a box over the doorway, then it learns your face
from about 5 s at the laptop, then you step out of view for 15 s so it learns what in the empty
picture only looks like a person (the chair). `--door`, `--face` or `--furniture` redoes one
part. `--face-dark` (in the evening, lights off, just the LED strip) adds samples of your face in
that light to the daytime ones; in a dark picture a face that doesn't match counts as "can't
tell", never as someone else. Only face embeddings (numbers, no pictures), the doorway box and the furniture boxes are
kept, in `~/.local/share/appy/`. No frame is saved or sent anywhere.

- **The workbench camera** looks down at the table and sees no face: a body there is Tudor while
  he's in the room, never an arrival.
- **The hallway** (seen through the doorway) doesn't count: in the doorway box but shorter than
  80% of it is someone further off.
- **Furniture** is learned on top of setup while he's at the workbench or out: whatever stays in
  the same spot for 10 s with no face in it. The workbench camera learns its own (its chair)
  the same way while he's at the desk or out, kept as `bench_furniture` in `presence.json`.

- **The laptop camera's light** is on while Appy runs.
- **Without a camera that can see** (not set up, dark, another app using it), Tudor counts as in
  the room, and Appy says no hello or bye. When it sees again it picks up from where it went
  blind: in the room, silently; out (he'd left before the lights went off), still out until he's
  seen coming in, which gets the hello with the real time away (heard in the dark: he's back,
  no hello).
- **Switches:** `APPY_PRESENCE=0` turns the cameras off. `APPY_PRESENCE_CAMERAS=laptop` leaves
  the workbench camera to Dummy. `APPY_CAMERA_LAPTOP` / `APPY_CAMERA_BENCH` pick a device by
  hand.
- **Checks:** `dev/watch_presence.py` prints live what Appy sees (walk around and watch it).
  `APPY_PRESENCE_DEBUG=1 appy` prints it every second while Appy runs.
  `dev/check_presence.py` checks what the model says.

## Tablet

The workbench tablet (a Galaxy Tab 3 on Android 4.2) is Appy's screen (`tablet/`, design in
`docs/superpowers/specs/2026-12-12-vision-design.md`, piece 1). `main.py` serves it at
`http://<laptop>:8003/tablet`; it took over from ATLAS's tablet page and keeps its look and
keyboard.

- **HOME:** the DUMMY tile opens the arm UI (port 8080) with `‹ HOME` pointing back here, and
  says whether the arm's server is up. The APPY tile shows his state and "N new" when something
  arrived while the tablet was in the arm UI. The page is cached by the tablet's browser: with
  Appy off it says "can't reach Appy" and the DUMMY tile still works.
- **SHOWN:** what Appy put on the tablet, newest first (the last 20): pinch or double-tap to
  zoom, swipe or ◂ OLDER / NEWER ▸. Something new jumps there by itself, unless the tablet is in
  the arm UI. Ask "put that on the tablet" / "draw that on the tablet": the `show_on_tablet` tool
  sends the last screenshot Appy looked at, the last whiteboard capture, or text he writes
  (Markdown; a ```` ```mermaid ```` block is drawn as a diagram, with one fix by the model if it
  doesn't parse, else shown as text with "couldn't draw this diagram"). A screenshot is never
  sent unless asked. Files: `~/.local/share/appy/shown/` (images at most 2048 px wide).
- **NOTES:** type a note on the tablet, SEND. It shows in the overlay as a "from the tablet"
  bubble; click it to copy it. "Copy that" (within 2 minutes: it's also a plain "understood"),
  "copy it to the clipboard" (within 15 minutes) or "copy my last note" puts it on the clipboard
  by voice (through Klipper). Appy sees the note on your next turn, so "what did I
  just write?" works; he doesn't answer every note out loud. Notes:
  `~/.local/share/appy/tablet-notes.jsonl`.
- **Pairing:** on the laptop the page needs no pairing. For the tablet, say "pair the tablet":
  Appy says a 6-digit code (also in the chat and the terminal), good for 5 minutes; type it on
  the tablet. It stays paired (a long-lived cookie). Over Wi-Fi only the page and
  `/api/tablet/*` answer (the API only to a paired tablet); the rest of port 8003 is for the
  laptop.
- **Measurement requests:** a Claude Code session runs
  `bin/appy-request "<title>" "<item>" ["<item>" ...]` (e.g. `"Arm geometry" "ArUco ID 3 to arm
  base"`). The checklist shows at the top of NOTES; fill in what you have and SEND, or SKIP.
  Appy says one line about it if you're in the room and not in focus mode. The answers become a
  tablet note (a copyable bubble). With `--wait` the command waits up to 9 minutes and prints
  the answers, so the session gets them directly; Claude Code must run it with a 600000 ms Bash
  timeout (its default 2 minutes cuts the wait short). `--wait-for <id>` waits again on a
  request already sent, without sending it twice (the id is printed when it's sent). It exits
  non-zero when Appy isn't running.
- **Switches:** `APPY_TABLET=0` turns it all off (no server, no tool). `APPY_TABLET_HOST`
  (default `0.0.0.0`) is the address it listens on; `127.0.0.1` keeps it to the laptop.
  `DUMMY_URL` (default `http://127.0.0.1:8080`) is where Dummy's server is checked (one setting for everything that talks to Dummy).
  `APPY_MMDC` points at another `mmdc`.
- **Diagrams** need the renderer installed once:
  `cd tablet/mermaid && PUPPETEER_SKIP_DOWNLOAD=1 npm ci` (it uses `/usr/bin/google-chrome`,
  no second Chrome). Without it a diagram is shown as text.
- **Checks:** `dev/check_tablet.py` serves the page with sample items on
  `http://127.0.0.1:8013/tablet` (`--lan` for the real tablet, `--shot DIR` for screenshots).
  `dev/check_mermaid.py` draws sample diagrams (`--fix` asks the model to fix a broken one).

**Moving over from ATLAS (once, by hand).** So two servers never claim the tablet:

1. In ATLAS, Settings → Tablet: turn off "tablet on the LAN" (`tablet_lan`).
2. On the tablet, set the browser's start page (and home-screen shortcut) to
   `http://192.168.0.200:8003/tablet`, then say "pair the tablet" to Appy and type the code.
3. Make the old command name call Appy's, so instructions that say `atlas-request` keep
   working. Replace `~/.local/bin/atlas-request` with:

   ```sh
   #!/bin/sh
   # atlas-request: now Appy's measurement requests (bin/appy-request in the appy checkout)
   exec /home/tudor/dev/appy/bin/appy-request "$@"
   ```

   and `ln -s "$PWD/bin/appy-request" ~/.local/bin/appy-request` for the new name.

## Screenshots

One list of every screenshot (`screenshots/`): his own (Spectacle's folder,
`~/Pictures/Screenshots`, `APPY_SCREENSHOTS_DIR`; read only), the ones Appy took when asked to
look, the whiteboard photos, and the pages sent back from the Lab Hub's smartboard
(`~/Pictures/Smartboard`, `APPY_SMARTBOARD_DIR`, kept forever).

- **The panel:** "open my screenshots" shows it as a card in the overlay, "close the
  screenshots" (or its ✕) hides it. The model opens and closes it however it's said, and along
  with anything else in the same breath ("open my screenshots and play some music"). A click selects a screenshot and copies it; drag one into
  another app, or onto the Smartboard or Tablet target that shows during a drag.
- **Sending:** "send it over to the smartboard" (the Lab Hub's board on the TV) or "...to the
  tablet": the selected one, else the screen as it is now, else the last look (with its age).
  The model picks it however it's said, and along with anything else in the same breath ("send
  it to the smartboard and play some music"). Nothing is sent unless his words name the place. The board gets a PNG at most 2048 px; it lists what was sent
  in its strip of recent pictures.
- **Back from the board:** the board's "Send to workstation" puts the page at the top of the
  panel, and Appy says one line ("Got the smartboard"). When the board is full of pictures, he
  says that too.
- **Switches:** `APPY_SCREENSHOTS=0` turns it all off. Thumbnails and board copies are cached
  in `~/.local/share/appy/screenshots/`.

## Screen sight

Appy can look at the laptop screen when asked, knows which app Tudor is in, and opens and closes
apps.

- **"Look at this"** (`look.py`, the `look` tool): "look at this", "check this out", "what's on my
  screen?", "look at this window", "look at both screens". Spectacle takes the screenshot in the
  background (no prompt, no notification); "the screen" is the monitor the active window is on.
  The Mac's Gemma describes it in a side call (reasoning off, 250 tokens, 20 s), and only the
  description (≤ 120 words) goes into the chat; the image never does. The last 20 screenshots are
  kept in `~/.local/share/appy/looks/`, and "put it on the tablet" sends the last one there.
  Appy never takes a screenshot nobody asked for. `APPY_LOOK=0` turns it off.
- **What he's in** (`activity.py`, `kwin.py`, `kwin_scripts/activity.js`): at startup Appy loads a
  KWin script (`appy-activity`, through `org.kde.kwin.Scripting`; unloaded when he quits) that tells
  his D-Bus service `org.appy.Activity` which window is active, which are open, and where the
  screens are. Window information only, never pixels. He keeps the app in front (Claude Code and
  its project come from the process tree: a `claude` process under the window, its working
  folder), today's time per app and project in `~/.local/share/appy/activity/<date>.json` (time
  counts only while presence has Tudor in the room), and each of Tudor's turns gets a one-line
  hint such as `On his screen now: Claude Code on appy, 40 min`. It's a hint, not part of the
  system prompt. `APPY_ACTIVITY=0` turns the watcher off (then `apps` can only open).
- **Privacy:** browsers, messengers and mail are known by app name only (their window titles are
  dropped as they arrive); password managers and private/incognito windows are dropped entirely,
  as is anything in `APPY_ACTIVITY_PRIVATE` (comma-separated window classes or app names, e.g.
  `APPY_ACTIVITY_PRIVATE=discord,signal`). Window titles never reach the disk or the hint.
- **Apps** (`apps.py`, the `apps` tool): "open the slicer", "close Bambu Studio", "what's open?".
  Names are matched against the installed `.desktop` entries (plus a few aliases: "the slicer" is
  Bambu Studio, "the arm" is Dummy's app); the app starts with `kstart --application` in its own
  scope (so stopping Appy doesn't stop it), or comes to the front if it's already open. Closing is
  KWin's `closeWindow()`, the same as clicking the X, so "save changes?" still shows; nothing is
  ever killed. The app is found by its name, never by a window title ("close dummy" isn't the
  terminal titled "dummy : claude"). With several windows of an app he closes the active one or
  asks which. A word that's only part of a name ("open the spec", "kill the system") isn't acted
  on: he asks "did you mean Spectacle?". He won't close the terminal he runs in or his overlay.
- **Screen remarks** (`presence/screen.py`, 4.5 PR 5): now and then Appy brings up what Tudor is
  doing, through the same openers, spacing and backing off as 4.4's (see "Openers" under
  Presence). Three event lines: a long stretch in one app or project (90 min at the desk; a
  detour under 2 min doesn't end it, time at the workbench or out of the room doesn't count), a
  notable app just opened and in front (Bambu Studio, with how the printer is, KiCad and its
  editors, Dummy's app; `APPY_SCREEN_APPS=KiCad,FreeCAD` sets the list, with the names Appy gives
  the apps: its own friendly names in `activity.py`, else the app's menu name;
  `APPY_SCREEN_APPS=none` turns these lines off), and coming
  back to a Claude Code project after 3+ days away (once he's been on it 5 min, and only if they haven't talked while he was on it that day). And a `screen`
  opener that takes its turn with the other kinds: what he's on and for how long, or today's
  total for it. Only while the cameras have him settled at the desk, banter only, each thing at
  most once a day (remembered with the greeting seeds, so a restart doesn't repeat it), never on
  a window switch, never a window title, nothing about messengers. Two of them unanswered and he
  backs off as for any opener. `APPY_SCREEN_REMARKS=0` turns them off; so do `APPY_ACTIVITY=0`
  and `APPY_OPENERS=0`. `dev/check_screen_remarks.py` checks what the model says.
- **Checks:** `dev/check_look.py [--at screen|screens|window]` takes a real screenshot and asks
  the Mac (timings and the description). `dev/check_activity.py [seconds]` loads the watcher for
  a while and prints what Appy would know. Both unload the KWin script when done.

## Claude Code

Appy hears Claude Code's hooks and status line (design: piece 3 of
`docs/superpowers/specs/2026-12-12-vision-design.md`), as ATLAS did.

- **The hook:** `bin/appy-hook` (standard library only, run as `python3 -I -S`). `appy-hook event`
  posts a hook's few fields (event, session, folder, notification type, subagent id; never
  the prompt, messages or tool input), its entrypoint (Agent SDK sessions, `sdk-…`, are
  ignored) and the pid of the `claude` process above it to
  `http://127.0.0.1:8004/api/claude/event`. `appy-hook statusline` posts the status line's
  `rate_limits` to `/api/claude/usage` and prints the status line,
  `appy-44 · Opus · 5h 42% ↻16:40 · 7d 13%`. It never slows Claude down: ~1 s at most, always
  exit 0, and silent when Appy is off (the status line still prints).
- **The endpoint** (`claude_server.py`) is loopback-only: other machines, odd `Host`s, anything
  with an `Origin` (a browser), non-JSON bodies and bodies without a sane `Content-Length` are
  refused, and a connection that stalls is dropped after 5 s. It runs with the tablet off too.
- **Sessions** (`claude_sessions.py`): one per session, `running` after a prompt, `waiting` on a
  permission prompt, a question or input, `finished` at Stop, `failed` at StopFailure, gone at
  SessionEnd; the project is the worktree's folder ("appy-44") and its branch. Only those names
  and the state ever reach Appy's prompt. A session whose `claude` process is gone (it crashed,
  or its terminal was closed: no SessionEnd) is never announced and is dropped within a minute,
  badge included.
- **What he says** (`claude_news.py`, a self-started turn like the printer news):
  - "Claude on appy-44 needs your permission": always, in focus mode too, about 5 s after it
    asks (one you answer straight away isn't announced). Still waiting 10 minutes later: once
    more, never a third time. Answered means the session moved on: the tool ran (PostToolUse, of
    the same thread: a background subagent's tools don't count), or a new prompt or a stop; a
    line still due or queued for it is then dropped. A second prompt in the same turn is a new
    wait with its own line. One case still slips through: a tool you approve within those 5 s
    that then runs longer (a long Bash command) is announced once, since its PostToolUse only
    comes when it's done.
  - "Finished": only for a turn that ran over 10 minutes (`APPY_CLAUDE_FINISH_MIN`), and only when you're not looking at that
    session (its terminal or editor in front, from the window watcher, and presence has you at the
    desk). In focus mode it waits for banter.
  - Lines a few seconds apart become one ("appy-44 and Dummy both finished"). While you're out of
    the room they wait, and come as one "while you were out" when you're back (in the hello).
  - The tablet's APPY tile shows "1 Claude waiting".
- **Usage** (`claude_usage.py`): "show my usage", "what's the claude usage like?", "show me the
  usage limits", "how close am I to the limit" makes a model turn that must call the
  `claude_usage` tool (like the weather): the card comes up with the 5-hour and weekly windows
  (bar, percentage, reset time; "updated N min ago" when the numbers are over 10 minutes old: they
  only refresh while a session runs) and Appy says the numbers in his own words, and how old
  they are when they're over 10 minutes old (the turn's hint tells him: from the tool's result
  alone he left it out). With no numbers yet there's no card and he says why; a window with none
  yet he says he doesn't have. The tool's result is dropped from the history after the
  turn, so a later ask gets fresh numbers. Like the weather and music cards, the card flies back
  by itself after ~14 s (hovering keeps it up; a click sends it back sooner). While it's up, "close
  the usage card" closes it (said as a ready-made "Put away."), and so does a bare "put it away" /
  "close it" within 2 minutes of the card coming up or being talked about. Only asks that name Claude, "my usage", the usage
  limits, the plan usage or the card bring it up ("what's the limit?", "the CPU usage" or "my usage
  of the printer" are left to the model); a bare "how's the usage", or a follow-up on one window
  ("and the weekly one?", "when does it reset?"), only while the card is up or within those 2
  minutes. Whisper's "clawed", "claw" or "cloud" usage counts as Claude's ("is it cloudy" stays
  the weather's), and so does an "um" or "thanks" around the ask or the close. When a window crosses 80% Appy says so once and the
  card comes up for ~14 s; at 95% a last warning. Not while you're out (said when you're back if
  it still holds); in focus mode too. Numbers and warnings: `~/.local/share/appy/claude-usage.json`.
- **Switches:** `APPY_CLAUDE_WATCH=0` silences everything he'd say on his own about Claude
  (sessions and running hot) and the tablet badge; the card still works. `APPY_CLAUDE_PORT`
  (default 8004) moves the endpoint (`appy-hook` reads the same variable, or `--port`).
- **Checks:** `dev/check_claude_hooks.py` replays a session (start, prompt, permission, stop,
  a hot status line, end) through the real `appy-hook` into a test endpoint on a free port and
  prints what Appy would do. `dev/claude_settings.py` prints the change below as a diff against
  your current `~/.claude/settings.json` (`--json` for the whole file); it never writes.

**Switching the hooks from ATLAS to Appy (once, by hand, when you're happy with it).** Back the
file up first (`cp ~/.claude/settings.json ~/.claude/settings.json.bak-atlas`), then replace the
`hooks` and `statusLine` keys with these, leaving every other key as it is. `PostToolUse` stays
(async, so it never holds Claude up): it's how Appy knows a waiting session was answered. The
paths assume Appy runs from `~/dev/appy-main`:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "-I",
              "-S",
              "/home/tudor/dev/appy-main/bin/appy-hook",
              "event"
            ],
            "timeout": 5
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "-I",
              "-S",
              "/home/tudor/dev/appy-main/bin/appy-hook",
              "event"
            ],
            "timeout": 5,
            "async": true
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "-I",
              "-S",
              "/home/tudor/dev/appy-main/bin/appy-hook",
              "event"
            ],
            "timeout": 5,
            "async": true
          }
        ]
      }
    ],
    "Notification": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "-I",
              "-S",
              "/home/tudor/dev/appy-main/bin/appy-hook",
              "event"
            ],
            "timeout": 5,
            "async": true
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "-I",
              "-S",
              "/home/tudor/dev/appy-main/bin/appy-hook",
              "event"
            ],
            "timeout": 5
          }
        ]
      }
    ],
    "StopFailure": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "-I",
              "-S",
              "/home/tudor/dev/appy-main/bin/appy-hook",
              "event"
            ],
            "timeout": 5
          }
        ]
      }
    ],
    "SessionEnd": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3",
            "args": [
              "-I",
              "-S",
              "/home/tudor/dev/appy-main/bin/appy-hook",
              "event"
            ],
            "timeout": 5
          }
        ]
      }
    ]
  },
  "statusLine": {
    "type": "command",
    "command": "/usr/bin/python3 -I -S /home/tudor/dev/appy-main/bin/appy-hook statusline"
  }
}
```

To go back, restore the backup. ATLAS itself is untouched.

## Whiteboard

Turn Dummy's workbench camera to the whiteboard by hand and say "grab the whiteboard" (or "read
the whiteboard for Fifi"). Appy says "on it" and reads it in the background (`whiteboard/`,
design in `docs/superpowers/specs/2026-12-12-vision-design.md`, piece 4); 10-30 s later he says
one line: "Got it: two to-dos and a diagram, filed under Fifi. It's on the tablet."

- **What it does:** three frames over a second, keeps the sharpest; finds the board: first
  locally, as a large bright, colourless, solid region (not one mostly at full white: that's a
  window), else by its frame (a closed four-sided outline from the edges, plain and colourless
  inside: a board as grey as a light wall, a third of the frame wide). If neither finds it, a
  small side call (~2.5 s) asks Gemma on the whole frame whether there's a whiteboard and where;
  only then is "I don't see the board" said, when Gemma says there's none. The board is
  straightened from its corners (or cut out of Gemma's padded box, straightened when its frame
  shows inside), so the read sees the board alone at the most detail it can. It's cleaned
  (divides by a blurred copy, so glare goes and the board turns white). Gemma reads it in one
  side call (reasoning off, JSON, ~6-10 s): the text copied exactly, unreadable parts listed,
  never guessed, and each diagram as Mermaid. To-dos are lines the board marks (a box, `TODO`, `to do:`,
  items under a "To do" heading). Diagrams are drawn with the tablet's Mermaid renderer (one fix
  by the model); one that won't draw shows as the cropped photo of that area, "couldn't turn this
  into a diagram". One whose labels are mostly "???", "[?]" or empty isn't drawn: its photo shows
  instead, "couldn't read this diagram", and the desk note has no Mermaid for it.
- **A board it can't read:** when most of it is unreadable (60% of its lines, diagrams and listed
  unreadable parts; 40% when the board is under 1000 px wide in the frame, where the model has
  made labels up; `whiteboard/read.py`), nothing is filed and no tasks: the photo is shown on the
  tablet and kept, and Appy says he could see the board but couldn't read most of it, and why
  (the board's width in pixels: "the camera's too far, move it closer"; else glare or faint
  marker). On the first real test (T1) the board was ~500 px wide, letters ~10 px: unreadable.
- **Where it goes:** a desk note "Whiteboard, 12 Dec: <title>" in the project named (General when
  none is named or the desk doesn't know it), with the Markdown and the Mermaid as fenced blocks
  under it, and each to-do as a task there. The photo and the Markdown stay on the laptop:
  `~/.local/share/appy/whiteboard/<date>-<hash>.jpg` and `.md`. The tablet gets the cleaned photo,
  the text and each diagram (`show_on_tablet("last_whiteboard")` brings them back). "Copy that"
  (within 15 minutes) copies the Markdown, ready to paste into Claude.
- **One at a time:** asking again while it reads gets "still reading the last one". The result is
  said even in focus mode and is never dropped as stale; it waits until you've finished talking.
- **The camera:** with Dummy's server running, Appy asks it for its plain full-size frame
  (`/frame.jpg?raw=1&full=1`, 1920×1080). An older Dummy server ignores `full=1` and sends its
  640-wide preview: then Appy says "Dummy's camera only gives me a small preview; Dummy's server
  needs updating" instead of taking the camera from it (update RobotArmControl to the branch with
  `full=1`). Only when Dummy's server isn't running does Appy open the camera himself, at
  1920×1080 MJPG, borrowing it from presence for ~3 s (presence reopens it at 640×480 after).
- **Turning it back:** 15 minutes after a capture, if the camera still shows the same board, Appy
  says once "Camera's still on the whiteboard, by the way" (only while you're in the room and not
  in focus mode; he keeps looking every minute for up to 2 hours). It's judged from the frames
  alone: Dummy only pushes its marker-pose health to its own UI's live feed, so that isn't used.
- **Switch:** `APPY_WHITEBOARD=0` turns it off (no tool, no route). `DUMMY_URL` (as for the
  tablet) is where Dummy's server is.
- **Check (test T1):** `.venv/bin/python dev/check_whiteboard.py photo.jpg` (or `--dummy` for the
  camera, `--synthetic` for a drawn test board) runs the whole read against the Mac with nothing
  filed or shown, prints where the board is (its size in pixels and which way found it: bright
  region, frame edges or the model's box), the JSON, the to-dos and the timings, and saves every
  step's image and the Markdown to a temp dir. `--crop-from-model` asks Gemma where the board is
  even when it's found locally.
- **Needs on the Mac:** the desk's multi-line note body is new. Until `appy_memory` is deployed
  (`appy_memory/deploy/deploy.sh`), the desk keeps only the note's title line and Appy says the
  full text is in the `.md` on the laptop.

## Long-term memory

Durable facts live on the Mac mini, in a git repo at `~/appy-data` (`memory/core.md` plus one
markdown note per topic). The memory service (`appy_memory/`, FastAPI on port 8765) owns every
read and write. At startup Appy puts `core.md` and the note index into its system prompt; the
model can then call `memory_read`, `memory_remember` and `memory_forget`. Each change is a commit
whose message carries the session id. When Appy quits, it uploads its session log to
`~/appy-data/logs/` and deletes the local copy; logs that couldn't be uploaded go up at the next
start. If the Mac is unreachable, Appy starts without long-term memory.

Laptop `.env`: `MEMORY_URL=http://100.103.162.57:8765` and `MEMORY_TOKEN=<shared token>`.
Mac `~/appy-memory/.env`: `MEMORY_TOKEN=<same token>`, `MEMORY_DIR=~/appy-data`,
`MEMORY_HOST=0.0.0.0`, `MEMORY_PORT=8765`. The service is plain HTTP with a bearer token, and
`0.0.0.0` also exposes it on the LAN; since the laptop only uses Tailscale, binding to the
Mac's Tailscale IP (`MEMORY_HOST=100.103.162.57`) is safer.

```sh
appy_memory/deploy/deploy.sh        # copy to the Mac, run its tests, (re)start under launchd
ssh macmini tail -f appy-memory/service.log         # one line per remember/forget/undo/upload
ssh macmini git -C appy-data log --stat             # history of every memory change
curl -X POST -H "Authorization: Bearer $MEMORY_TOKEN" $MEMORY_URL/undo   # undo the last change
.venv/bin/python dev/check_memory_tools.py          # live check that the model calls the tools
```

Set `APPY_DUMP_PROMPT=1` to write the exact system prompt and facts of a run to `<session>.prompt.txt` next
to its log.

### The lite Appy's voice

The lite Appy on the lab board gets the same Kokoro voice, made on the Mac mini: the board's laptop is
too slow for it (1.2 to 1.7 s of work per second of speech; the Mac takes about 0.3). `appy_voice/` is a
service of its own on port 8766, apart from the memory service: a sentence in, the audio out. It runs on
the Mac's CPU, so it takes none of the model's GPU allowance.

The voice (about 0.8 GB on the Mac) is in memory only while someone holds it: a minute after the last
`/hold` or `/speak` its process ends. If macOS reports memory pressure it goes at once and stays away for
a minute; the service then answers 503, and whoever asked shows the text only.

```sh
appy_voice/deploy/deploy.sh        # on the workstation, in Appy's folder: install or update it
ssh macmini tail -f appy-voice/service.log    # loaded, unloaded and why; never what he says
```

On the board (`lite_voice.py`) he starts about a second after his text shows. He's silent with the screensaver on,
with the voice button by the board's volume bar off, and once the workstation's Appy is back; typing cuts him
short, and "stop" while he talks only silences him. After the install, lab-hub's `./lite-settings.sh` gives lite
the address and key.

The first run copies Kokoro's two files (about 350 MB), makes the service's key and adds
`LITE_VOICE_URL` and `LITE_VOICE_TOKEN` to `.env`. The service listens on `MEMORY_URL`'s address, the
Mac's Tailscale one.

### Learning from conversations (the consolidator)

You don't have to say "remember". After a session's log reaches the Mac, the memory service
reads it in the background: it cuts the transcript into ~2.5k-token windows, asks the model which
notes each window adds durable facts to (project details, decisions, preferences; never small
talk), and rewrites those notes with the new facts folded in. Code checks every rewrite (title and
gist kept, bullets only, under the size cap, actually changed). What Appy filed in the desk stays
there, but journal news can correct a note: a separate, small model call names the lines the news
shows are no longer true ("the pump is finished" once it broke), and code replaces or removes just
those, never adding one. A task you tick by asking him counts as such news too. The result waits as a proposal in
`~/appy-data/pending/<note>.json`, one per note, for you to approve in the overlay; nothing reaches
memory without that (unless auto-approve is on, below). While you're talking to Appy the consolidator waits (the laptop pings
`/activity` at each turn), so it never competes with live chat for the model.

Mac `~/appy-memory/.env` additions: `BASE_URL=http://100.103.162.57:1234/v1` (LM Studio listens on
the Tailscale IP only), `MODEL=google/gemma-4-26b-a4b`, optionally `CONSOLIDATOR_EFFORT` (default
`none`: same quality as `low` here, 15x faster), `CONSOLIDATOR_WINDOW_TOKENS` (2500),
`CONSOLIDATOR_IDLE_SECONDS` (120), and `CONSOLIDATOR_DUMP=1` to write every prompt and output to
`~/appy-data/dumps/`.

If LM Studio crashes mid-request (it answers with a 400, e.g. out of GPU memory), the window is
tried again later, like when the model is unreachable; a window that crashes it 3 times is
skipped so it can't hold up later sessions.

#### GPU memory on the Mac

macOS lets the GPU use only about 16 GB of the Mac mini's 24 GB, and the model takes 15.6 GB, so a
long prompt it hasn't cached (a consolidator window, or two requests at once) used to crash LM
Studio with `Insufficient Memory`. `appy_memory/deploy/local.appy.gpu-limit.plist` raises the limit
to 20 GB at every boot. Install it once (it needs your Mac password):

```sh
scp appy_memory/deploy/local.appy.gpu-limit.plist macmini:/tmp/
ssh -t macmini 'sudo install -m 644 -o root -g wheel /tmp/local.appy.gpu-limit.plist /Library/LaunchDaemons/ && sudo launchctl bootstrap system /Library/LaunchDaemons/local.appy.gpu-limit.plist'
ssh macmini sysctl iogpu.wired_limit_mb    # 20480
```

Reload the model afterwards (`lms unload --all && lms load …`) so LM Studio picks the new limit up.

```sh
ssh macmini grep consolidator appy-memory/service.log    # one line per session processed
curl -H "Authorization: Bearer $MEMORY_TOKEN" $MEMORY_URL/proposals   # what's waiting for review
curl -H "Authorization: Bearer $MEMORY_TOKEN" $MEMORY_URL/settings    # {"auto_approve": …}
.venv/bin/python dev/check_consolidator.py 2             # live check on 7 fixture sessions
```

### Reviewing what Appy learned

Proposals show up in a memory panel that floats above the chat while the chat is open (below
it when Appy sits near the top of the screen). It shows one note at a time: the title, what
changed (removed lines struck through, new ones in white) and **Approve**, **Deny** and **Edit**
(Edit opens the whole note as text; Save checks it keeps the title, the description line and
"- " bullets). Scroll over the panel, or use ▲ ▼, for the next one ("2 of 3"). **Approve all**
approves every note that isn't being edited or redone; **Later** hides the panel until something
new arrives (or the next launch), without deciding anything. If the note changed since the
proposal was written (a fact remembered or forgotten meanwhile), the panel shows "updating…"
while the Mac redoes it against the current note; review it again when it comes back. While a
proposal is being redone it can still be denied or edited; a saved edit keeps the facts
remembered since and leaves out the ones forgotten since. The panel refreshes when Appy starts, after each decision, and every minute.

Every change to memory (a remember, a forget, an approved, edited or auto-approved proposal)
shows up as a small centred pill in the chat, one per burst: "Remembered a fact", "Remembered 3
facts", "Forgot a fact". Hover it and it unfolds into the facts themselves (a replaced fact
struck through), with **Undo**, which takes back everything in that pill. Only the newest
pill's Undo is live; the "Undid" pill that follows offers "Undo earlier" to go further back.
Undoing an approved proposal puts it back in the panel; undoing an auto-approved one just
reverts it.

Appy knows about every change right away: his memory in the system prompt is built once at
startup (so the prompt stays cached), and changes made during the session ride along with your
next message as a short note with the facts themselves, like
`[Memory changed since your last reply: note 'bench' now also says: The PSU is a Korad
KA3005P.; no longer says: The PSU is a Riden RD6024.]`.

**Auto-approve.** Right-click the panel pill → **Auto-approve memories** (shown while Appy runs).
With it on, nothing waits for review: what the consolidator learns is committed straight away
(still through the same checks) as `memory: … [auto]`, and a "Remembered …" pill with Undo
shows up if Appy is running. Turning it on also approves what's already waiting. The setting
lives on the Mac (`~/appy-data/settings.json`), so it holds across launches and covers sessions
processed while the laptop is off.

`dev/mock_backend.py --memory --busy` sends three sample proposals and answers the panel and
the auto-approve toggle, for working on the panel without the Mac (`--busy` keeps the chat
open; `MOCK_PORT` and the overlay's `APPY_WS_URL` / `APPY_PILL_ADDR` run it beside a real Appy).
