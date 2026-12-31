"""Is this Fifi, not a person? She says "fi-fi" with a small, made-up voice (400-900 Hz, and nothing lower:
her speaker is 26 mm), and Whisper, which has to write something, makes "Tee Tee Tee" or a name of it.

Measured 31 Dec: of her nine words, 57 % or more of the voiced moments are that high, with under 1 % of
the sound below 350 Hz. Of 55 recorded lines of Tudor's one was that high, and it had more than 1 % there.
In a line said together with her there are moments of a person's voice, also quiet ones: it stays."""
import numpy as np

RATE = 16000
FRAME, HOP, FFT = 1024, 512, 2048
LOUD_DB = 20  # moments this much under the loudest one don't count
VOICED = 0.6  # how alike a sound is to itself one period later
HIGH_HZ = 380  # her lowest, "fiii..." when she's sleepy, sinks to about 330
SHARE = 0.55  # of the voiced moments
LOW = 0.01  # of their sound, in the middle one
FEWEST = 4  # voiced moments: less says nothing
PERSON_DB, PERSON_LOW, PERSON = 35, 0.02, 2  # this many moments, no quieter, with this much of a low voice

_window = np.hanning(FRAME)
_bends = np.fft.irfft(np.abs(np.fft.rfft(_window, FFT)) ** 2)[:FRAME]
_bends = _bends / _bends[0] + 1e-3  # what the window alone does to a sound's likeness to itself
_hz = np.fft.rfftfreq(FFT, 1 / RATE)
_low, _all = (_hz > 80) & (_hz < 350), (_hz > 80) & (_hz < 4000)


def _pitch(alike: np.ndarray) -> float:
    """Hz: the shortest period that's about as good as the best one. 0: none."""
    best = alike[16:230].max()  # 70 to 1000 Hz
    if best < VOICED:
        return 0.0
    for i in range(17, 229):
        if alike[i] >= 0.85 * best and alike[i - 1] <= alike[i] >= alike[i + 1]:
            return RATE / i
    return 0.0


def is_fifi(audio: np.ndarray) -> bool:
    """`audio`: a whole line, float32 at 16 kHz."""
    if len(audio) < FRAME:
        return False
    frames = np.stack([audio[i:i + FRAME] for i in range(0, len(audio) - FRAME + 1, HOP)]).astype(np.float64)
    power = np.abs(np.fft.rfft((frames - frames.mean(1, keepdims=True)) * _window, FFT)) ** 2
    level = 10 * np.log10(power.sum(1) + 1e-12)
    heard = level > level.max() - PERSON_DB
    power, loud = power[heard], level[heard] > level.max() - LOUD_DB
    alike = np.fft.irfft(power, axis=1)[:, :FRAME]
    alike = alike / (alike[:, :1] + 1e-12) / _bends
    pitch = np.array([_pitch(a) for a in alike])
    low = power[:, _low].sum(1) / (power[:, _all].sum(1) + 1e-12)
    if ((pitch > 0) & (pitch < HIGH_HZ - 80) & (low > PERSON_LOW)).sum() >= PERSON:
        return False
    voiced = loud & (pitch > 0)
    return bool(voiced.sum() >= FEWEST and (pitch[voiced] >= HIGH_HZ).mean() >= SHARE
                and np.median(low[voiced]) < LOW)
