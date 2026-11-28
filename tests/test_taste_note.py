"""The music note: parsed against his library, created once, read without ever failing."""
import json
import unittest

from taste.note import MusicNote, NoteReader, dislike_line, ensure_note, parse
from tests.fakes import capture_stdout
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


class StubLib:
    """Just the two calls parse makes."""
    def __init__(self, artists, playlists=(), titles=()):
        self._a, self._p = list(artists), list(playlists)
        self._t = [type("T", (), {"title": t})() for t in titles]

    def artists(self): return self._a
    def playlists(self): return [{"name": p} for p in self._p]
    def tracks(self): return self._t


class NoteTests(unittest.TestCase):
    def setUp(self):
        self.printed = capture_stdout(self)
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

    def test_word_boundaries(self):
        lib = StubLib(["Chon", "Yes"])
        n = parse("- Heavy: Chonky riffs and yesterday", lib)
        self.assertEqual(n, MusicNote())
        self.assertEqual(parse("- Heavy: Chon, Yes", lib).vibe_artists["heavy"], {"Chon", "Yes"})

    def test_bullets_and_bold_labels(self):
        lib = StubLib(["Queen"], ["prog and shit"])
        for line in ("* Heavy: Queen", "\u2022 Heavy: Queen", "- **Heavy:** Queen", "- HEAVY: Queen"):
            self.assertEqual(parse(line, lib).vibe_artists["heavy"], {"Queen"}, line)
        self.assertEqual(parse("- **Chill:** prog and shit", lib).vibe_playlists["chill"],
                         {"prog and shit"})

    def test_dislike_lists(self):
        lib = StubLib(["Simon & Garfunkel", "Florence and the Machine"])
        n = parse("- Dislike: Hello by Adele and Creep by Radiohead.", lib)
        self.assertEqual(n.dislike_songs, {("Hello", "Adele"), ("Creep", "Radiohead")})
        n = parse("- Dislikes: Nickelback and Creed.", lib)
        self.assertEqual(n.dislike_artists, {"Nickelback and Creed"})  # not library artists: kept whole
        n = parse("- **Dislike:** Simon & Garfunkel, Florence and the Machine; Creed", lib)
        self.assertEqual(n.dislike_artists,
                         {"Simon & Garfunkel", "Florence and the Machine", "Creed"})
        n = parse("- dislike: Sound of Silence by Simon & Garfunkel and Nickelback", lib)
        self.assertEqual(n.dislike_songs, {("Sound of Silence", "Simon & Garfunkel")})
        self.assertEqual(n.dislike_artists, {"Nickelback"})

    def test_unquoted_titles_with_and_stay_whole(self):
        lib = fixture_library()
        n = parse("- Dislike: Tudor doesn't like Salt and Pepper by Some Band.", lib)
        self.assertEqual((n.dislike_songs, n.dislike_artists), ({("Salt and Pepper", "Some Band")}, set()))
        n = parse("- Dislike: Tudor doesn't like Me, Myself & I by G-Eazy.", lib)
        self.assertEqual((n.dislike_songs, n.dislike_artists), ({("Me, Myself & I", "G-Eazy")}, set()))
        n = parse("- Dislike: Tudor doesn't like Mumford and Sons.", lib)
        self.assertEqual(n.dislike_artists, {"Mumford and Sons"})
        n = parse("- Dislike: Metallica and Queen", lib)
        self.assertEqual(n.dislike_artists, {"Metallica", "Queen"})

    def test_quoted_names_are_atomic(self):
        n = parse('- Dislike: Tudor doesn\'t like "Salt, and Pepper" by "Me & You".', StubLib([]))
        self.assertEqual(n.dislike_songs, {("Salt, and Pepper", "Me & You")})
        n = parse('- Dislike: Tudor doesn\'t like "Mumford and Sons".', StubLib([]))
        self.assertEqual((n.dislike_songs, n.dislike_artists), (set(), {"Mumford and Sons"}))

    def test_dislike_line_round_trips(self):
        lib = StubLib(["Queen"])
        for song, artist in (("Salt and Pepper", "Me & You"), ("Me, Myself & I", "G-Eazy"),
                             ("Hello by Adele", "Dr. Dre; Co."), ('Say "Hi"', "Mumford and Sons")):
            n = parse(dislike_line(song, artist), lib)
            self.assertEqual(n.dislike_songs, {(song.replace('"', "'"), artist)})
            self.assertEqual(n.dislike_artists, set())
        n = parse(dislike_line(None, "Simon, and Garfunkel"), lib)
        self.assertEqual((n.dislike_songs, n.dislike_artists), (set(), {"Simon, and Garfunkel"}))

    def test_and_and_ampersand_match_in_the_picker_compare(self):
        from taste.match import normalize
        self.assertEqual(normalize("Mumford & Sons"), normalize("Mumford and Sons"))

    def test_dislike_leads(self):
        lib = StubLib([])
        for lead in ("Tudor doesn't like ", "I never listen to ", "I don't like ", "Tudor doesn\u2019t like "):
            n = parse(f"- Dislike: {lead}Hello by Adele.", lib)
            self.assertEqual(n.dislike_songs, {("Hello", "Adele")}, lead)
        self.assertEqual(parse("- Dislike: I don't like Nickelback and Creed.", lib).dislike_artists,
                         {"Nickelback and Creed"})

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
