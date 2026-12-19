import base64
import io
import unittest
import wave

import cv2
import numpy as np

from phone import media
from phone.media import MediaError


def _wav(rate=16000, channels=1, width=2, seconds=0.1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\x00" * (int(rate * seconds) * channels * width))
    return buf.getvalue()


class TestPhoneMedia(unittest.TestCase):
    def test_wav_round_trip(self):
        t = np.linspace(0, 1, 1600, endpoint=False)
        x = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        out = media.decode_wav(media.encode_wav(x, rate=16000))
        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(out.shape, x.shape)
        self.assertLessEqual(float(np.max(np.abs(out - x))), 1 / 32768)

    def test_encode_clips(self):
        out = media.decode_wav(media.encode_wav(np.array([2.0, -2.0], np.float32), 16000))
        self.assertTrue(np.all(np.abs(out) <= 1.0))

    def test_wav_wrong_format(self):
        for kw in ({"rate": 44100}, {"channels": 2}, {"width": 1}):
            with self.assertRaises(MediaError, msg=str(kw)):
                media.decode_wav(_wav(**kw))
        with self.assertRaises(MediaError):
            media.decode_wav(b"not a wav")

    def test_wav_too_long(self):
        with self.assertRaises(MediaError):
            media.decode_wav(_wav(seconds=30.5))
        media.decode_wav(_wav(seconds=30.0))

    def test_jpeg_decode_and_garbage(self):
        img = np.full((8, 8, 3), 200, np.uint8)
        ok, buf = cv2.imencode(".jpg", img)
        self.assertTrue(ok)
        self.assertEqual(media.decode_jpeg(buf.tobytes()).shape, (8, 8, 3))
        with self.assertRaises(MediaError):
            media.decode_jpeg(b"garbage")
        with self.assertRaises(MediaError):
            media.decode_jpeg(b"")

    def test_b64_cap_and_garbage(self):
        self.assertEqual(media.b64(base64.b64encode(b"hello").decode(), 10), b"hello")
        for bad in (123, None, "!!!not base64!!!"):
            with self.assertRaises(MediaError):
                media.b64(bad, 10)
        with self.assertRaises(MediaError):
            media.b64(base64.b64encode(b"x" * 11).decode(), 10)

    def test_hear_silence_is_empty(self):
        self.assertTrue(media.is_silent(np.zeros(100, np.float32)))
        self.assertFalse(media.is_silent(np.full(100, 0.1, np.float32)))

    def test_image_kind(self):
        cases = {
            "jpg": b"\xff\xd8\xff\xe0" + b"\0" * 8,
            "png": b"\x89PNG\r\n\x1a\n" + b"\0" * 8,
            "heic": b"\0\0\0\x18ftypheic" + b"\0" * 8,
            "webp": b"RIFF\x00\x00\x00\x00WEBPVP8 ",
            "gif": b"GIF89a" + b"\0" * 8,
        }
        for kind, data in cases.items():
            self.assertEqual(media.image_kind(data), kind)
        self.assertEqual(media.image_kind(b"\0\0\0\x18ftypmif1"), "heic")
        self.assertIsNone(media.image_kind(b"\0\0\0\x18ftypmp42"))
        self.assertIsNone(media.image_kind(b"just some text"))


if __name__ == "__main__":
    unittest.main()
