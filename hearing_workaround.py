"""HEARING-WORKAROUND(respeaker): temporary rules for while the laptop mic hears the music.

Until the ReSpeaker's echo cancelling (APPY_ECHO_CANCEL) has held up with the new speakers, songs
playing through the speakers leak into the mic: lyrics get transcribed as Tudor, and vocals can
hide the pause that ends his turn. With APPY_MIC_HEARS_MUSIC=1, and only while Riff is
playing:
- music commands are forced only for short messages (tools.music_call strict mode), so a
  sung "play it again" doesn't replace the song;
- a turn is closed after UTTERANCE_CAP_S of non-stop "speech" (hearing.over_cap);
- a spoken turn counts only when it says his name ("Appy", or "Happy" as Whisper often
  writes it, said first or last), or starts within FOLLOW_UP_S of his reply to such a
  turn ("yes"): seen
  live, he answered lyrics and noise ("Oh, my God.", "Bravas!"). APPY_MUSIC_NEEDS_NAME=0
  turns just this rule off, and it's off by itself while the ReSpeaker cancels the music.
Unset, none of this applies. The first two still do while the ReSpeaker cancels: the board can't
say whether it really does. Removal: docs/hearing-workaround.md.
"""
import os

from names import APPY, DO_ME, DO_ME_FIRST, HAPPY_GO_SUNG, addressed
from robots.router import stop_target

UTTERANCE_CAP_S = 15.0
FOLLOW_UP_S = 8.0  # after Appy's reply, an answer to it needs no name
FOLLOW_UP_GRACE_S = 1.0  # speech that began just as he finished still answers him


def enabled() -> bool:
    return os.getenv("APPY_MIC_HEARS_MUSIC", "").strip() == "1"


def strict_music(source: str, riff) -> bool:
    """Should this turn's music commands be strict? Only spoken ones, while Riff plays."""
    return enabled() and source == "voice" and riff.is_playing()


def utterance_cap(riff) -> float | None:
    """The longest a spoken turn may run right now, or None for no limit."""
    return UTTERANCE_CAP_S if enabled() and riff.is_playing() else None


def judge(source: str, riff, text: str, after_reply: float | None,
          robots_too: bool = False, cancelling: bool = False) -> str:
    """Is this turn Tudor? "ok": it counts (and Appy's reply to it opens a follow-up
    window); "follow_up": no name, but it started within FOLLOW_UP_S of Appy's last reply
    to an "ok" turn (`after_reply`: seconds from that reply's end to when this speech
    began; None: no such reply), so it counts as an answer, and opens no window of its own
    (a lyric that slips in can't keep the door open); "drop": the music, not Tudor. Only
    spoken turns while music plays are ever anything but "ok". With `robots_too`, a line
    addressed to Dummy or fifi counts too, though not by "Do me" alone unless it's a stop. `cancelling`: the ReSpeaker takes the music out of this
    mic (EchoCancel.active), so no name is needed; APPY_MUSIC_NEEDS_NAME=1 asks for it anyway."""
    needs_name = os.getenv("APPY_MUSIC_NEEDS_NAME", "").strip()
    if not enabled() or source != "voice" or needs_name == "0" or (cancelling and needs_name != "1"):
        return "ok"
    said = text.replace("\u2019", "'")
    if not riff.is_playing() or APPY.search(HAPPY_GO_SUNG.sub("", said)):
        return "ok"
    if robots_too:
        # sung, "do me down" is a lyric (live, 23 Dec: "Do me" became Dummy): another name, or a stop
        if (to := addressed(DO_ME.sub(r"\g<lead>", said))) and to.who != "appy":
            return "ok"
        if DO_ME_FIRST.match(said) and stop_target(said):
            return "ok"
    if after_reply is not None and -FOLLOW_UP_GRACE_S < after_reply < FOLLOW_UP_S:
        return "follow_up"
    return "drop"
