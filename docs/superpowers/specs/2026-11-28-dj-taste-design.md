# DJ taste: Appy plays, continues, fixes and builds music from Tudor's taste

## Why
DJ mode (PR #20) can play what Tudor names and control playback. Music is one of Appy's
three core features (with robot commands and tasks/reminders), so it should be smart:
Appy should know Tudor's taste and fall back on it whenever a request leaves room.
- Tudor asks for one song and doesn't queue anything: when it ends, Appy keeps playing
  on his own, in that song's vibe, from Tudor's taste.
- "Play something heavy / chill / smooth": Appy picks from Tudor's music for that vibe.
- Anything Appy queues himself fits the vibe of the song Tudor started with.
- Mishearings (today: "pranks" for Prince, "call my bullies" for Karma Police, "Hovet
  by basement"): Appy plays the closest thing in Tudor's music, not a random result.
- Appy makes and edits playlists: "make me a heavy gym playlist", "save this as a
  playlist", "add this to my gym playlist".
- Repeat as a proper option: "put this on repeat", "loop this song", "repeat the
  playlist", "stop repeating".

## Goals / non-goals / anti-goals
- Goal: a taste core (library index + vibe tags + a "music" memory note) that every
  music feature uses.
- Goal: the five features above, each usable on its own, built in phases.
- Goal: Appy learns likes into the "music" note through the existing consolidator and
  review card (Tudor's preferred route), plus explicit "remember…"; dislikes only when
  Tudor says so ("I don't like this song/artist").
- Goal (Tudor): the pillars are bulletproof: every phase is live-checked against the
  real library and players before the next starts.
- Non-goal (Tudor): learning from skips.
- Non-goal: Spotify's "similar tracks", "related artists", audio features (energy,
  valence). New Web API apps can't use them (deprecated Nov 2024); vibe comes from the
  model's knowledge, the note and the library.
- Non-goal: auto-DJ on Riff. Riff can't be told what to play; auto-DJ runs on Appy's
  player only.
- Anti-goal: Appy talking over the music to announce his own picks (silent; the card
  shows them).
- Anti-goal: a slow or wrong next song while Tudor works. Continuation must be instant
  and never invent a song.
- Anti-goal: playing something Tudor said he dislikes.

## Approaches (Tudor picked C)
- A. Model picks every time (note + library digest → named songs → search). Most
  flexible, discovers new music; 2–5 s local-model call per pick, can invent songs, no
  song index for mishearing fixes.
- B. Tagged library index; picks are code (sample by vibe tag, weighted by the note).
  Instant, never invents; library only, no discovery, quality bounded by the tags.
- **C. Both:** B is the backbone for continuation, vibe plays, mishearing fixes and the
  bulk of playlists; the model adds a few "new in the same vein" songs, maps free-form
  asks to vibes, and names playlists.

## Design

### 1. Library index (laptop, `taste/library.py`)
- Sources: liked songs (369 today) and the tracks of Tudor's playlists (25 playlists,
  ~1,600 tracks). Per track: uri, title, artist(s), album, album uri, which playlists it
  is in, liked or not.
- Cache: `~/.cache/appy/library.json`. Built in the background at startup when missing,
  refreshed in the background when older than 24 h (and after Appy edits a playlist).
  Startup never waits for it; until it exists the features below degrade to today's
  behaviour.
- Check field names live: Spotify has been renaming playlist fields (`tracks` →
  `items` in some responses).

### 2. Vibe tags (laptop, `taste/tags.py`)
- The model tags each **artist** in the index (not each track) with 1–3 vibes from a
  fixed list, plus up to 2 genre words. Fixed vibes: `heavy, energetic, upbeat, chill,
  smooth, mellow, sad, dark, focus, party, romantic, nostalgic`. Batches of ~40 artists
  per call, JSON output (schema), temperature 0.1. Cached in
  `~/.cache/appy/artist_tags.json`; only new artists are tagged on refresh.
- Playlist names are signals too: a track in "cruising 80s" or "winter" carries those
  words, so a request for "winter" vibes finds it.
- Track vibe = its artist's vibes, overridden by the music note (below) where it says so.

### 3. The "music" note (Mac, memory vault, slug `music`)
- A normal memory note (≤800 tokens). The vault only accepts `- ` bullet lines after
  the title and gist, and the rewrite prompt writes third-person sentences, so the note
  is flat bullets with a leading label:
  ```
  # Music
  > Tudor's taste: what he plays per vibe, what he dislikes
  - Heavy: Tudor reaches for Metallica, Megadeth, Three Days Grace and his "Symbiote Spiderman Gym" playlist.
  - Chill: Tudor likes Anri and Masayoshi Takanaka (city pop) and his "winter" playlist.
  - Dislike (heavy): Wind of Change is too light when he asks for heavy.
  - Dislike: Tudor never wants Nickelback.
  - At the bench Tudor wants energetic music.
  ```
- Parsing (laptop): a line labelled with a vibe word gives that vibe's preferred artists
  and playlists; names are found by matching against the library index (artist and
  playlist names), not by grammar. `Dislike (vibe):` applies only to that vibe;
  `Dislike:` applies everywhere. Other lines are context for the model only.
- **Likes** are learned the way all memory is today: the consolidator picks up what Tudor
  says he likes from conversation ("Plini is my focus music"), as proposals in the review
  card; plus explicit `memory_remember(..., slug="music")`. No consolidator changes and
  no Mac redeploy: the note is seeded once with the labelled-bullet shape above, and
  rewrites keep an existing note's format.
- **Dislikes are explicit only (Tudor's call).** "I don't like this song / this artist /
  this band", "I hate this song", "never play this again" → tool
  `music_dislike(target: "song"|"artist")`: code resolves what's actually playing (title
  and artist from the active player), saves `- Dislike: Tudor doesn't like <song> by
  <artist>.` or `- Dislike: Tudor doesn't like <artist>.` to the music note right away
  (an explicit remember: no review, the usual chat chip with Undo), adds it to the
  picker's exclusions at once, and skips to the next song. Forced-call phrases cover the
  wordings above (controls rule: only while something is playing). Nothing is learned
  from skips.
- The laptop reads it once at startup (`MemoryClient.read("music")`) and again after a
  memory change, parses the bullets into: per-vibe preferred artists/playlists, and
  dislikes (artists or songs). Unparseable lines are ignored, never fatal.

### 4. Picker (laptop, `taste/picker.py`) — the backbone
- `pick(vibe_words, n, seed=None, exclude=recent+queued) -> list[Track]`:
  - Candidates: index tracks whose tags or playlist names match the vibe words (or, with
    a `seed` track, the seed artist's vibes).
  - Weights: artists the note lists for that vibe ×4, liked ×2, the seed's artist ×1
    (variety: at most 2 in a row from one artist), else ×1.
  - Never: note dislikes, anything played this session in the last 2 hours.
  - Deterministic given a random seed (testable).
- Discovery (the model layer): `suggest(vibe or seed, n)` asks the model for n songs in
  the same vein that are *not* in the library; each is resolved by Spotify search and
  kept only if the top hit's title and artist match closely. Used for ~1 in 5 picks in
  auto-DJ and ~20% of a generated playlist. Never blocks a pick: if it's slow or fails,
  the picker's choice is used.

### 5. Features on top
- **Vibe plays.** `play_music(kind="vibe", query="heavy")`: the model maps the words to
  vibes (free-form: "music for soldering at 2 am" → focus, chill); the picker fills
  Appy Radio and auto-DJ continues.
  The tool schema gains `kind: vibe`.
- **Auto-DJ.** Spotify's queue can't be cleared or reordered by an app, so auto-DJ never
  uses it (leftover picks would play before Tudor's next request, and his own queued
  songs would wait behind Appy's). Instead Appy plays from a private playlist of his own,
  **"Appy Radio"** (created once, reused, marked "Made by Appy"): on a single-song or
  vibe request he replaces its contents with the seed + the next 2 picks and plays it
  as a context; on every track change (watched over MPRIS) he appends picks so 2 are
  always ahead, and trims played tracks beyond the last ~50. Any other request (a song
  by name, a playlist, album, artist, liked songs) simply replaces the context: nothing
  leaks. Tudor's own "queue X" uses Spotify's queue as today and plays next, ahead of
  the radio. Stops when Tudor plays something that isn't a single song or vibe, pauses
  for >30 min, says "stop", or playback moves to Riff. Silent: the card shows each song.
  (This also removes the album-offset workaround for single songs: the seed plays inside
  Appy Radio.) Needs the playlist scopes of phase 5, so it moves after them.
- **Mishearing fix.** Before searching, `play_music` matches the query against the
  index (titles, artists, "title by artist", playlist names) with fuzzy + phonetic
  similarity (`rapidfuzz` token ratio and Double Metaphone via `jellyfish`, new
  dependencies). A library match above a threshold wins over Spotify's top hit; if
  Spotify's top hit is itself in the library, it's used. Otherwise, today's search.
  Thresholds tuned on today's real mishearings (kept as test cases) and on correct
  requests that must not be "corrected".
- **Playlists.** New scopes `playlist-modify-private playlist-modify-public` (one more
  `appy spotify-login`). Tool `music_playlist(action, name?, vibe?, size?)`:
  - `create` (vibe + size, default 25): picker + discovery, model names it unless Tudor
    did, saved private, then Appy offers to play it.
  - `save_session`: this session's played tracks, in order.
  - `add` / `remove` the current song to/from a playlist named by Tudor (his own, or
    Appy's). **Tudor's own playlists (Tudor's call):** add without asking; remove only
    after a yes/no ("Remove Karma Police from Gym?"), asked by Appy and confirmed by
    Tudor's next turn. Appy's own playlists are edited freely.
  - Appy's playlists carry a marker in the description ("Made by Appy") so they can be
    told apart; the index refreshes after any edit.

### 5b. Repeat
- `music_control` gains `repeat_song`, `repeat_all`, `repeat_off`, set through MPRIS
  `LoopStatus` (`Track`, `Playlist`, `None`) on the active player, so it works on Riff
  and on Appy's player. `now_playing` reports the loop state; the card shows a small
  loop mark while a song repeats.
- Forced-call phrases: "repeat this (song)", "put it/this on repeat", "loop this (song)",
  "repeat the playlist/album", "stop repeating", "turn off repeat" (controls rules: only
  while a player is open).
- Auto-DJ doesn't top up Appy Radio while the song repeats, and resumes when repeat is
  turned off. Playing something new by name turns repeat off first, so a new request
  isn't stuck looping.

### 6. Where things run
All of it on the laptop, inside the Appy process (`taste/` package), except the note
(Mac vault, via the existing memory client) and its learning (consolidator on the Mac).
Model calls (tagging, discovery, vibe mapping, naming) use the same OpenAI-compatible
server as Appy, on background threads, never during a live turn's critical path except
vibe mapping (one short call, or a keyword shortcut for the fixed vibe words).

## Phases (each ships on its own)
0. Repeat (small; MPRIS LoopStatus, forced phrases, card mark).
1. Library index + mishearing fix.
2. Vibe tags + picker.
3. Playlists (scopes, create/save/add/remove) and Appy Radio.
4. Vibe plays + auto-DJ on Appy Radio (continuation, top-up, stop rules).
5. Music note: seeding it, reading it into the picker, explicit dislikes (`music_dislike`).
6. Discovery mixed into auto-DJ and playlists.

## Calls made by Claude (correct any)
- Fixed list of 12 vibes for tags; free-form asks are mapped onto them.
- Tag artists, not tracks.
- Auto-DJ runs on a private "Appy Radio" playlist (never Spotify's queue), 2 ahead;
  stops after 30 min paused or on any request other than a single song or a vibe.
- Music note is flat labelled bullets (vault rule); names parsed by matching the library.
- Discovery ≈ 1 in 5 auto-DJ picks, ≈ 20% of a generated playlist.
- No repeats within 2 hours; at most 2 in a row by one artist.
- Generated playlists are private, 25 songs by default, marked "Made by Appy".
- Edits to Tudor's own playlists: add freely, remove after a yes/no (Tudor agreed).
- Built on branch `feat/dj-taste`, stacked on `feat/dj-mode` (rebase after PR #20 merges).

## Left to the builder
Exact weights and thresholds, the tagging prompt, the playlist-name prompt, module
boundaries inside `taste/`, how the MPRIS track-change watch is shared with
`ActivePlayer.watch`, and the consolidator prompt wording.

## Live findings (taste)
- Task 0 (repeat): Riff and spotifyd both set and read back MPRIS `LoopStatus` (`Track`, `Playlist`, `None`); no Web API fallback needed.
- Task 1 (library): `/playlists/{id}/tracks` is retired (403 for every playlist); `/playlists/{id}/items` works for Tudor's own playlists (22 of 25). Playlists owned by others (e.g. "Symbiote Spiderman Gym" by eren, NFS Most Wanted, Metallica: Complete) can't be read at all (403), though they still play by name; they're skipped by the index. Playlist objects name the count field `items`.
- Task 1 (library, after the fix): 768 tracks, 181 artists, 25 playlists (3 skipped), 369 liked, built in ~9 s. Top artists: Metallica, Nirvana, John Mayer, AC/DC, Gary Moore, Plini, Chon, Owl Nest. None of the songs misheard during the DJ-mode test (Karma Police, Purple Rain, Kiss, No One Like You, Covet) are in the library, so the mishearing fix helps for library music; other names rely on Spotify's own fuzzy search.
- Task 2 (mishearing fix, dry run on the real library + real Spotify search): 34/34. Fixed: "heart shaped bucks" → Heart-Shaped Box, "leper messy ah" → Leper Messiah, "dire's eve" → Dyers Eve, "the unforgiven three" → The Unforgiven III, "plenty" → Plini, "all nest" → Owl Nest, "megadef" → Megadeth, "polyfia" → Polyphia. Left alone (not in the library): Yellow, Hello, Hotel California, Billie Jean, The Killers, The Beatles, The Police, The Smiths, Coldplay, The Weeknd. Matcher ≈1 ms per query.
- Task 3 (tags): the real model returns an empty list for 10+ artists unless the schema forces one entry per artist (fixed: per-batch schema with exact counts and a name enum). All 181 artists tagged, ~30 s per batch of 40. Samples: Metallica heavy/metal; Anri nostalgic, upbeat/city pop; D'Angelo romantic, smooth/r&b; Plini energetic, focus/prog metal; Norah Jones chill, mellow; Radiohead dark, sad. Vibe spread: smooth 65, energetic 61, nostalgic 45 … chill 13, party 11 (chill and party are thin, so the picker's widening matters).
- Task 4 (picker): live picks were on-vibe for heavy (Metallica, AC/DC, Owl Nest, Nirvana), smooth (Gary Moore, John Mayer, SRV), focus (Chon, Plini, Dream Theater), chill (Norah Jones, Sade, Stan Getz, widened from 13 chill artists) and "winter" (his playlist). Free-form "music for soldering at 2am" mapped to chill+dark+focus in ~1.2 s. Picks take 1–13 ms. With few artists for a vibe one artist can dominate ("romantic": 6/10 John Mayer).
- Task 5 (playlists, live, dev/playlists_check.py): `POST /me/playlists` works (the `/users/{id}/playlists` fallback isn't needed); `DELETE /playlists/{id}/items` takes the `{"items": [{"uri": ...}]}` body. A 10-song heavy playlist (Metallica, Guns N' Roses, Nirvana, Ozzy...), add / already there / remove on a Made-by-Appy list, remove from one of his own asks first and the yes removes it, save_session, and Appy Radio (made, filled, played from the seed on Appy's player, appended, trimmed, reused by a fresh instance) all worked; every test playlist was deleted afterwards (unfollowing your own playlist deletes it).
- Task 6 (auto-DJ, live, dev/autodj_check.py; sessions simulated with dev/autodj_session_sim.py): Appy Radio plays from the seed with shuffle off (spotifyd honours it), keeps 2 ahead as songs end, the card follows each radio song, repeat stops top-ups, a playlist stops the auto-DJ. A song Tudor queues plays with Appy Radio still reported as the context (so it's told apart by not being one of the radio's songs). First picks after Karma Police were Nirvana, Microwave, Slayer: a seed's vibes were matched as "any one of" them. Now songs closest to the seed's whole vibe come first (by the song's own artist, not featured ones), the seed's artist mixes in instead of leading, and an artist gets at most 2 of any 10 songs with many-song artists damped (sqrt): Karma Police → Modern Baseball, Sorority Noise, The Hotelier; 20-song sessions top out at 4 songs by one artist (was 11 of 20 D'Angelo after John Mayer). Chill → Stan Getz, Norah Jones, Sade, Jack Johnson.
- Task 7 (music note, live, dev/note_check.py): the Mac had no `music` note; `ensure_note` made it (its one line becomes the gist). A test line `Heavy: Owl Nest and Megadeth` was read back as both artists, and heavy picks shifted from 17% to 27% those two (Nirvana and Metallica still lead: ×4 is damped by the per-artist sqrt and the 2-in-10 spacing); forgetting the line put the picks back. Dislike lines are written quoted (`- Dislike: Tudor doesn't like "<song>" by "<artist>".`) so names with and/&/commas are never split.
- Task 8 (dislikes, live, dev/dislike_check.py): on Appy's player "I don't like this song" (Paranoid Android) saved `- Dislike: Tudor doesn't like "Paranoid Android" by "Radiohead".` to the note and skipped; an artist dislike (Sorority Noise) dropped that artist's song Appy Radio had just lined up and topped up with Death Cab for Cutie before skipping; the chip's Undo (memory undo of each commit) took both lines out and the song was pickable again. Over 200 real picks neither the disliked song nor artist came up (Black Sabbath's "Paranoid" still does). The dislike goes to whatever the active player shows over MPRIS: with Riff playing, it's Riff's song that's disliked and skipped, and Riff's MPRIS can be ahead of Spotify's Web API by a song for a moment.
- Task 9 (discovery, live, dev/discovery_check.py): the local model plus search takes 4–14 s, so playlists are made at once (picker songs plus anything already found) and a background fill swaps up to 20% new songs in after #10 about 15 s later. 25-song chill: answered in 0.7 s, 10 of 10 suggestions real and new, 5 swapped in (Khruangbin, Lianne La Havas, Leon Bridges, Corinne Bailey Rae, Thievery Corporation). Heavy first returned 1 suggestion: the model named the listed artists' famous songs (already his); the request now asks for exactly 2n, artist first, other artists. Chill by main artist is only 14 songs / 9 artists, so a 25-song chill playlist widens: featured artists no longer count (Owl Nest metalcore feat. chill artists was in it), and chill widens to mellow then smooth, not focus (Tudor's focus is prog/djent: Dream Theater, Animals As Leaders were in it). Now: Norah Jones, Sade, Jack Johnson, Stan Getz, Michael McDonald, Neil Young, Snow Patrol, Death Cab for Cutie, plus the 5 new songs.
- End-to-end (the real Appy driven with typed turns over the overlay socket, dev/e2e_turns.py; mic muted): auto-DJ, transport, repeat, vibes, mishearings (enter sand man, gary more, hell euphoria), Yellow by Coldplay kept, non-music phrases (notes, shopping list, oven) not taken for playlist commands, playlists and dislikes with Undo all worked; replies in 1–11 s. Fixed from it: a vibe card named the previous song; the model called create for "add this to my X playlist" (now a same-name create asks, and a forced add/remove keeps its action); a dislike named a song just removed from the context (spotifyd's MPRIS lagged: Appy's own song now comes from the Web API); the model reworded a playlist error; repeat showed no card. "plenty" stays a vibe because Spotify has a real "Plenty". A day of live runs got Appy's client `429 QUOTA_EXCEEDED` for ~16 h on every playlist endpoint: Appy now honours Retry-After per endpoint family (persisted), caches the playlist list, and doesn't list playlists on every auto-DJ start. Under that real block: a song plays plainly, a vibe plays its first pick in its album and queues the rest, playlist actions say when Spotify allows them again.
- Voice at the bench (Tudor, laptop mic, playlists still rate-limited): songs, vibes ("very heavy" was Metallica, "more chill" TV Girl), skip, a misheard "something by park" (Linkin Park), dislike + Undo and "add that to my notes" all worked. Fixed from it: the vibe fallback's queued picks played ahead of what he asked for next (Spotify can't unqueue: the fallback now queues nothing, the album plays on); "another one from this album" became a skip (now `play_music` kind `same_album`, forced); skip/back named no song and the model made one up (they now name the song that started); "what's playing rn", "what was playing" and "Happy what's playing" (Whisper's "Appy") weren't checked; the model repeated its pre-tool sentence after the result (now dropped in code); and, the big one, lyrics and noise were answered as Tudor: while music plays a spoken turn now needs his name, or must come within 8 s of Appy's reply (hearing workaround). Still weak: vibes are per artist, so a soft song by a "heavy" artist (Linkin Park's "Waiting for the End") can come up; the music note starts empty, so "what can you say about my tastes?" has nothing beyond the session.
