"""HEARING-WORKAROUND(respeaker): temporary rules for while the laptop mic hears the music.

Until the ReSpeaker mic array (with its own echo cancellation) arrives, songs playing
through the speakers leak into the mic: lyrics get transcribed as Tudor, and vocals can
hide the pause that ends his turn. With APPY_MIC_HEARS_MUSIC=1, and only while Riff is
playing:
- music commands are forced only for short messages (tools.music_call strict mode), so a
  sung "play it again" doesn't replace the song;
- a turn is closed after UTTERANCE_CAP_S of non-stop "speech" (hearing.over_cap);
- a spoken turn counts only when it says his name ("Appy", or "Happy" as Whisper often
  writes it, said first), or comes within FOLLOW_UP_S of his last reply ("yes"): seen
  live, he answered lyrics and noise ("Oh, my God.", "Bravas!"). APPY_MUSIC_NEEDS_NAME=0
  turns just this rule off.
Unset, everything behaves exactly as before. Removal: docs/hearing-workaround.md.
"""
import os
import re

UTTERANCE_CAP_S = 15.0
FOLLOW_UP_S = 8.0  # after Appy's reply, an answer to it needs no name

_LEAD = r"^\W*(?:(?:hey|ok(?:ay)?|so|yo)[,.!]?\s+)?"
# "Appy" anywhere ("skip it, Appy"); "Happy" (a common word in songs) only as the first
# word, with a comma or before what a request starts with
_NAMED = re.compile(
    rf"\bappy\b|{_LEAD}happy(?:\s*[,.!:]|\s+(?:what|what's|play|skip|pause|stop|next|resume|"
    r"turn|put|can|could|would|will|please|i|i'm|is|are|do|does|how|who|why|when|where|"
    r"tell|make|add|remove|go|set|repeat|shuffle|louder|quieter|lock|switch)\b)",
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


def not_for_me(source: str, riff, text: str, since_reply: float | None) -> bool:
    """Should this turn be dropped as the music, not Tudor? A spoken turn while music plays
    that doesn't say Appy's name and isn't an answer to his last reply (`since_reply`:
    seconds since he finished speaking, None if he hasn't yet)."""
    if not enabled() or source != "voice" or os.getenv("APPY_MUSIC_NEEDS_NAME", "").strip() == "0":
        return False
    if since_reply is not None and since_reply < FOLLOW_UP_S:
        return False
    return riff.is_playing() and not _NAMED.search(text.replace("’", "'"))
