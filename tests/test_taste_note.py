"""The music note: parsed against his library, created once, read without ever failing."""
import json
import unittest

from taste.note import MusicNote, NoteReader, ensure_note, parse
from tests.test_taste_match import fixture_library

TEXT = """# Music
Lines labelled with a vibe list what Tudor plays for it.
- Heavy: I play Metallica and Queen, and Nobody Real
- **Chill**: the prog and shit playlist
- Dislike: never play Hello by Adele.
- Dislike: Nickelback.
"""


class FakeMemory:
    def __init__(self, text=None, fail=False):
        self.text, self.fail, self.remembered = text, fail, []

    def read(self, slug):
        if self.fail:
            return json.dumps({"error": "long-term memory is unreachable right now"})
        if self.text is None:
            return json.dumps({"error": "there is no memory note called 'music'"})
        return json.dumps({"slug": slug, "text": self.text})

    def remember(self, text, slug=None):
        self.remembered.append((text, slug))
        self.text = text
        return "{}"


class NoteTests(unittest.TestCase):
    def setUp(self):
        self.lib = fixture_library()

    def test_parses_vibe_lines_against_the_library(self):
        n = parse(TEXT, self.lib)
        self.assertEqual(n.vibe_artists["heavy"], {"Metallica", "Queen"})
        self.assertEqual(n.vibe_playlists["chill"], {"prog and shit"})

    def test_unknown_names_ignored(self):
        n = parse(TEXT, self.lib)
        self.assertNotIn("Nobody Real", n.vibe_artists["heavy"])
        self.assertEqual(parse("- Heavy: Zzyzx Road", self.lib), MusicNote())

    def test_dislike_song_and_artist(self):
        n = parse(TEXT, self.lib)
        self.assertEqual(n.dislike_songs, {("Hello", "Adele")})
        self.assertEqual(n.dislike_artists, {"Nickelback"})

    def test_bad_lines_never_fatal(self):
        for text in ("", None, "- :", "- Heavy", "::::", "- Dislike:", "- Dislike: by", "\x00 - Heavy:"):
            self.assertIsInstance(parse(text, self.lib), MusicNote)

    def test_ensure_note_creates_once(self):
        mem = FakeMemory()
        ensure_note(mem)
        ensure_note(mem)
        self.assertEqual(len(mem.remembered), 1)
        self.assertEqual(mem.remembered[0][1], "music")
        ensure_note(FakeMemory(fail=True))  # unreachable: nothing written, no raise

    def test_memory_off_gives_empty_note(self):
        r = NoteReader(None, self.lib)
        r.refresh()
        self.assertEqual(r.note, MusicNote())
        down = NoteReader(FakeMemory(fail=True), self.lib)
        down.refresh()
        self.assertEqual(down.note, MusicNote())

    def test_refresh_reads_and_keeps_old_note_on_failure(self):
        mem = FakeMemory(TEXT)
        r = NoteReader(mem, self.lib)
        r.refresh()
        self.assertIn("heavy", r().vibe_artists)
        mem.fail = True
        r.refresh()
        self.assertIn("heavy", r.note.vibe_artists)


if __name__ == "__main__":
    unittest.main()
