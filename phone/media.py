"""Byte helpers for the phone server: WAV, JPEG, base64, image sniffing."""
import base64
import binascii
import io
import wave

import cv2
import numpy as np

IN_RATE = 16000
MAX_SECONDS = 30
SILENCE = 0.004  # same threshold the ear uses

_HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1", b"heif"}


class MediaError(ValueError):
    pass


def decode_wav(data: bytes) -> np.ndarray:
    """16 kHz mono 16-bit WAV (at most 30 s) -> float32 in [-1, 1]."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (IN_RATE, 1, 2):
                raise MediaError("wav must be 16000 Hz, mono, 16-bit")
            if w.getnframes() > IN_RATE * MAX_SECONDS:
                raise MediaError("wav longer than 30 s")
            raw = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as e:
        raise MediaError(f"unreadable wav: {e}") from e
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def encode_wav(samples: np.ndarray, rate: int = 24000) -> bytes:
    """float samples -> 16-bit mono WAV, clipped to [-1, 1]."""
    scaled = np.round(np.asarray(samples, dtype=np.float32) * 32768.0)
    pcm = np.clip(scaled, -32768, 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def decode_jpeg(data: bytes) -> np.ndarray:
    """Image bytes -> BGR array; MediaError if cv2 can't read it."""
    try:
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    except cv2.error as e:
        raise MediaError(f"unreadable image: {e}") from e
    if img is None:
        raise MediaError("unreadable image")
    return img


def b64(field: object, cap: int) -> bytes:
    """Base64 string -> bytes, at most `cap` bytes decoded."""
    if not isinstance(field, str):
        raise MediaError("expected a base64 string")
    # A decoded length of n needs ~4n/3 chars; reject before allocating.
    if len(field) > (cap + 2) // 3 * 4 + 4:
        raise MediaError("payload too large")
    try:
        out = base64.b64decode(field, validate=True)
    except (binascii.Error, ValueError) as e:
        raise MediaError("bad base64") from e
    if len(out) > cap:
        raise MediaError("payload too large")
    return out


def is_silent(audio: np.ndarray) -> bool:
    return audio.size == 0 or float(np.mean(np.abs(audio))) < SILENCE


def image_kind(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:8] == b"ftyp" and data[8:12] in _HEIC_BRANDS:
        return "heic"
    return None
