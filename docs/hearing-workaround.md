# Hearing workaround (temporary, until echo cancelling has held up)

**Tag:** `HEARING-WORKAROUND(respeaker)`. Find every piece with:

```sh
grep -rn "HEARING-WORKAROUND(respeaker)" --exclude-dir=target --exclude-dir=.venv .
```

## Why it exists

Appy's mic is always open, and it can hear the speakers. When Riff plays music, the song leaks into
it (first seen with the laptop's built-in mic):

- lyrics get transcribed as if Tudor said them, so a sung "play it again" or "skip"
  could control the music;
- song vocals look like speech to the voice detector, which can keep a turn open forever,
  because the pause that ends Tudor's sentence never shows up.

The fix is hardware: the ReSpeaker mic array, which does echo cancellation on the board. It's
here, and so are the Pebble V3 speakers. Until the cancelling has held up with them, this stays.

**Hardware note:** the ReSpeaker can only cancel audio it's given to play. `APPY_ECHO_CANCEL`
(`echo.py`, README "Hearing") does that: `copy` with the speakers on the PC, `board` with them on
the ReSpeaker's 3.5 mm output. Playback through the board is 16 kHz only. The rules below apply with
it on too.

**Measured 28 Dec 2026**, Pebbles on the laptop's jack, a song in the mic at about -16 to -20 dB:

- A plain copy cancelled nothing: a second volume on the board had it 20 dB too quiet, and it came
  20 ms after the sound did.
- Earlier with a shorter buffer: the laptop's output stumbled (60,000 errors), and the clocks never agreed.
- The copy first and the speakers 20 ms later: the two ends stay within 0.1 ms, once they've had about
  25 s and the mic's recording isn't restarted. In stereo the song goes down to about -37 dB (left
  channel) and -21 (right), in mono to -56 and -32.
- Whisper on 6 lines over the song, one try each, nothing turned down, exactly right on the right
  channel: 0 without the copy, 2 in stereo, 3 in mono (and the other 3 close). "Dummy, stop!" and
  "Stop!" both came through only in mono.
- **The right channel is the default since 31 Dec.** Live with Appy on the left one, he hardly heard
  Tudor over music. The same 6 lines with the copy in mono (`dev/echo_test.py --why`), song at -46 dB
  (left) and -27 (right): left 0 right, one of them not even detected as a voice; right 5 word for word,
  and "Appy skipped this song." for "skip". The left has less music, but the board takes the voice with it.
- 75 s of Appy's music at -25 dB with the copy on: the song never started the speech detector on the
  right channel (its one start was most likely Appy's own voice). One song or two, so not proof for all of them.
- The board's `AEC_AECCONVERGED` stays 1 once it has been, also with no copy at all: it can't tell
  whether the cancelling works.

**Measured 31 Dec 2026**, two guided recordings, Tudor over Appy's voice with and without a song (55 lines):

- Once the canceller has learned (some 15 s of sound), the best linear filter from what's played takes
  only 1 to 2 dB more out of the right channel: a second canceller in software isn't worth it. Before
  that Appy comes through 10 dB louder on the right, and over 30 on the left.
- Over a song the voice detector gave some whole lines of Tudor's under 0.2, at full loudness: no line
  began at all. With `whose.py` they begin.
- `PP_DTSENSITIVE` at 5 and more: Tudor over a song is 22 to 36 dB louder on the left than Appy alone;
  at 0, 3 to 7. The values were tried in rising order, so part of it may be the board learning.
- `whose.py` finds more on the right channel (49 lines) than on the left (24), at any setting. Whisper
  reads Tudor on the right, and hardly ever on the left.

## The pieces

| Piece | Where | What it does |
|-------|-------|--------------|
| The switch | `.env`: `APPY_MIC_HEARS_MUSIC=1`; `hearing_workaround.py` | Turns on the code rules below, and only while music is playing (Riff or Appy's player). Unset gives the old behaviour. |
| His name while music plays | `hearing_workaround.py` (`judge`, `FOLLOW_UP_S`; the name patterns are `names.py`'s), `main.py` (the check at the top of the turn loop, `replied_at`) | While the switch is on and music plays, a spoken turn counts only if it says "Appy" (or "Happy"/"Abby", Whisper's spellings of it, first or after a last comma; "Happy go/going to" only with "mode" after it, as in "Happy going to banter mode"), or in focus is addressed to Dummy or fifi ("Do me", Whisper's "Dummy", counts here only in a stop), or if Tudor started saying it within 8 s of Appy's reply to a turn that did. Such an answer opens no window of its own, so a lyric that slips in can't keep the door open. Everything else is logged as `[hearing] not for me` and dropped, quit words included. `APPY_MUSIC_NEEDS_NAME=0` turns just this rule off; since 31 Dec it's also off while the ReSpeaker cancels the music (`EchoCancel.active`; `=1` keeps it on), but not for Dummy's own mic. Seen live: Appy answered lyrics and noise ("Oh, my God.", "Bravas!"). |
| Strict music commands | `tools.py` (`music_call`, `STRICT_MUSIC_MAX_WORDS`), `main.py` (`strict_music=`) | While the switch is on and music plays, a spoken message only forces a music tool if it's at most 8 words, not counting a leading "hey Appy, can you". |
| Utterance cap | `hearing.py` (`over_cap`, `Ear(utterance_cap=)`, the capped block in `_listen_on`), `main.py` (`utterance_cap=`) | While the switch is on and music plays, a spoken turn is closed after 15 s of non-stop "speech". |
| Tests | `tests/test_hearing_workaround.py` (incl. `NameWhileMusicTests`), `UtteranceCapTests` in `tests/test_hearing.py`, `test_strict_music_rejects_long_lyrics` in `tests/test_misc.py` | |

## Turning it on

In `.env`: `APPY_MIC_HEARS_MUSIC=1`. `MIC_DEVICE` can stay empty: the ReSpeaker is picked by name.

**Tried and dropped: software echo cancellation.** PipeWire's
`libpipewire-module-echo-cancel` (WebRTC) on the laptop mic made things much worse. Recorded
side by side with music playing, Whisper got "can you pause it" 5/5 times from the raw mic
and 0/5 from the echo-cancelled one, which mostly turned speech into near-silence and
garble ("I can pause it, I can pause it", "Thank you."). With the music ducked while Tudor
talks, the raw mic is good enough.

## Removing it (once `APPY_ECHO_CANCEL` has held up with the Pebble V3s)

1. In `.env`, delete `APPY_MIC_HEARS_MUSIC` and `APPY_MUSIC_NEEDS_NAME`.
2. Delete `hearing_workaround.py`, `tests/test_hearing_workaround.py` and this doc.
3. Remove every remaining tagged spot (the grep above):
   - `hearing.py`: `over_cap`, the `utterance_cap` parameter and attribute, `cap`, and
     the capped block in `_listen_on`
   - `main.py`: the import, `utterance_cap=`, `strict_music=`, the "not for me" check at the top of the turn
     loop, `verdict` (also in the two `== "ok"` checks after a turn) and `replied_at`
   - `tools.py`: `STRICT_MUSIC_MAX_WORDS`, the `strict` parameter of `music_call` and its
     check, and the `strict_music` parameter of `forced_call`
   - `.env.example`
   - the tagged tests in `tests/test_hearing.py` and `tests/test_misc.py`
   - tests that use these: `ear.utterance_cap` in `tests/test_hearing.py`, the
     `cancelling` line in `tests/test_echo.py`, and the source checks that look for
     the tag in `tests/test_screen_wiring.py` and `tests/test_startup.py`
   - also: `strict` in `tests/test_router.py`
     (`test_small_talk_counts_as_words_while_the_mic_hears_the_music`), the `strict_music=`
     helpers and the `strict` loops in `tests/test_screenshots_voice.py`, `'verdict == "ok"'` in
     `tests/test_farewell.py`, and `"robots_too=focus"` in `tests/test_robots_wiring.py`
4. Drop the pointer to this doc from `CLAUDE.md` and the README's Music and Hearing sections.
5. Run the tests.

**Keep:** `whose.py` and `respeaker.py` (part of the cancelling, not of this);
`names.py` (the router uses its name patterns); `Heard`, `Ear._starts`, `Ear.utterance`
and the voice forwarder's extra fields (the router, `echo.py` and `main.py` need when a line began
and which it was); `import time` in `main.py`; the leading "Happy" in `tools._MUSIC_PREFIX`
(Whisper writes "Appy" that way with any mic); and ducking (`dj.Ducker`). Turning the music down
while Tudor or Appy talks is part of DJ mode, not of this workaround.
