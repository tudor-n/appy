"""Reading handwriting from the lab board (handwriting.py): what's refused, the side call, the
hints. A fake model; never the Mac."""
import struct
import unittest
import zlib
from types import SimpleNamespace

from handwriting import ReadError, Reader, artist_hints
from tests.fakes import capture_stdout
from tests.test_look import FakeClient


def png_header(width: int, height: int) -> bytes:
    """A PNG signature and an IHDR claiming width x height (no pixels behind it)."""
    ihdr = b"IHDR" + struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + ihdr + struct.pack(">I", zlib.crc32(ihdr))


PNG = png_header(300, 100)


class ReaderTests(unittest.TestCase):
    def test_reads_one_line(self):
        c = FakeClient(reply=' "play Midnight\nCity" ')
        self.assertEqual(Reader(c, "gemma").read(PNG), "play Midnight City")
        self.assertEqual(c.options, {"max_retries": 0, "timeout": 20})
        call = c.calls[0]
        self.assertEqual((call["model"], call["temperature"], call["reasoning_effort"]), ("gemma", 0, "none"))
        text, image = call["messages"][0]["content"]
        self.assertNotIn("Artists he plays", text["text"])
        self.assertTrue(image["image_url"]["url"].startswith("data:image/png;base64,iVBOR"))

    def test_quotes_inside_stay(self):
        self.assertEqual(Reader(FakeClient(reply='play "Intro"'), "gemma").read(PNG), 'play "Intro"')
        self.assertEqual(Reader(FakeClient(reply='"Intro" or "Outro"'), "gemma").read(PNG), '"Intro" or "Outro"')

    def test_nothing_legible_is_empty(self):
        for reply in ("NOTHING", "NOTHING."):
            self.assertEqual(Reader(FakeClient(reply=reply), "gemma").read(PNG), "")
        self.assertEqual(Reader(FakeClient(reply="nothing"), "gemma").read(PNG), "nothing")  # he may write it

    def test_refuses_what_isnt_a_fitting_png(self):
        for bad in (b"", b"GIF89a" + bytes(40), PNG[:20], png_header(4097, 10), png_header(0, 10)):
            c = FakeClient()
            with self.assertRaises(ValueError):
                Reader(c, "gemma").read(bad)
            self.assertEqual(c.calls, [])

    def test_model_away_or_cut_short(self):
        for c in (FakeClient(error=TimeoutError()), FakeClient(finish="length"), FakeClient(reply="")):
            with self.assertRaises(ReadError):
                Reader(c, "gemma").read(PNG)

    def test_hints_go_along(self):
        c = FakeClient(reply="hi")
        Reader(c, "gemma", hints=lambda: "The xx, AC/DC").read(PNG)
        self.assertIn("Artists he plays (use a name only if the writing matches):\nThe xx, AC/DC",
                      c.calls[0]["messages"][0]["content"][0]["text"])

    def test_a_failing_hint_doesnt_stop_the_reading(self):
        def broken():
            raise RuntimeError("no")
        out = capture_stdout(self)
        self.assertEqual(Reader(FakeClient(reply="hi"), "gemma", hints=broken).read(PNG), "hi")
        self.assertIn("no hints: RuntimeError", out.getvalue())


class HintTests(unittest.TestCase):
    def test_the_librarys_first_artists(self):
        library = SimpleNamespace(artists=lambda: [f"a{i}" for i in range(200)])
        hints = artist_hints(library).split(", ")
        self.assertEqual((len(hints), hints[0], hints[-1]), (150, "a0", "a149"))

    def test_nothing_known(self):
        self.assertEqual(artist_hints(None), "")
        self.assertEqual(artist_hints(SimpleNamespace(artists=lambda: [])), "")
