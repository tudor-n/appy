"""HEARING-WORKAROUND(respeaker): temporary rules for while the laptop mic hears the music.

Until the ReSpeaker mic array (with its own echo cancellation) arrives, songs playing
through the speakers leak into the mic: lyrics get transcribed as Tudor, and vocals can
hide the pause that ends his turn. With APPY_MIC_HEARS_MUSIC=1, and only while Riff is
playing:
- music commands are forced only for short messages (tools.music_call strict mode), so a
  sung "play it again" doesn't replace the song;
- a turn is closed after UTTERANCE_CAP_S of non-stop "speech" (hearing.over_cap);
- a spoken turn counts only when it says his name ("Appy", or "Happy" as Whisper often
  writes it, said first or last), or starts within FOLLOW_UP_S of his reply to such a
  turn ("yes"): seen
  live, he answered lyrics and noise ("Oh, my God.", "Bravas!"). APPY_MUSIC_NEEDS_NAME=0
  turns just this rule off.
Unset, everything behaves exactly as before. Removal: docs/hearing-workaround.md.
"""
import os
import re

UTTERANCE_CAP_S = 15.0
FOLLOW_UP_S = 8.0  # after Appy's reply, an answer to it needs no name
FOLLOW_UP_GRACE_S = 1.0  # speech that began just as he finished still answers him

_LEAD = r"^\W*(?:(?:hey|hi|ok(?:ay)?|yo)[,.!]?\s+)?"  # not "so": "so happy" is a lyric
# what a request to him starts with
_COMMANDS = (r"what|what's|whats|play|skip|pause|stop|next|resume|turn|put|can|could|would|"
             r"will|please|do|does|how|who|why|when|where|tell|make|add|remove|go\s+back|set|"
             r"repeat|shuffle|louder|quieter|volume|lock|switch|thanks|thank")
# "Appy" (and how Whisper spells it) anywhere; "Happy" (a common word in songs) and "Abby"
# only first, before what a request starts with (or "I", as in "I don't like this"), or
# last, after a comma, at the end of a request ("skip it, Happy")
_NAMED = re.compile(
    rf"\b(?:appy|appie|apy)\b|{_LEAD}(?:happy|abby)[\s,.!:?]+(?:{_COMMANDS}|i|i'm)\b|"
    rf"^\W*(?:{_COMMANDS})\b[^,]*,\s*(?:happy|abby)\W*$",
    re.IGNORECASE,
)


def enabled() -> bool:
    return os.getenv("APPY_MIC_HEARS_MUSIC", "").strip() == "1"


def strict_music(source: str, riff) -> bool:
    """Should this turn's music commands be strict? Only spoken ones, while Riff plays."""
    return enabled() and source == "voice" and riff.is_playing()


def utterance_cap(riff) -> float | None:
    """The longest a spoken turn may run right now, or None for no limit."""
    return UTTERANCE_CAP_S if enabled() and riff.is_playing() else None


def judge(source: str, riff, text: str, after_reply: float | None) -> str:
    """Is this turn Tudor? "ok": it counts (and Appy's reply to it opens a follow-up
    window); "follow_up": no name, but it started within FOLLOW_UP_S of Appy's last reply
    to an "ok" turn (`after_reply`: seconds from that reply's end to when this speech
    began; None: no such reply), so it counts as an answer, and opens no window of its own
    (a lyric that slips in can't keep the door open); "drop": the music, not Tudor. Only
    spoken turns while music plays are ever anything but "ok"."""
    if not enabled() or source != "voice" or os.getenv("APPY_MUSIC_NEEDS_NAME", "").strip() == "0":
        return "ok"
    if not riff.is_playing() or _NAMED.search(text.replace("\u2019", "'")):
        return "ok"
    if after_reply is not None and -FOLLOW_UP_GRACE_S < after_reply < FOLLOW_UP_S:
        return "follow_up"
    return "drop"
