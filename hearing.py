import collections
import math
import os
import queue
import re
import subprocess
import threading
import time
from typing import Callable

import numpy as np
import onnxruntime as ort
import torch
from huggingface_hub import hf_hub_download
from silero_vad import load_silero_vad
from transformers import WhisperFeatureExtractor

import asr
import mic
import names
from squeak import is_fifi

os.environ["KMP_DUPLICATE_LIB_OK"] = "True"

SAMPLE_RATE = 16000
CHUNK_SIZE = 512  # 32ms at 16kHz
SMART_TURN_SAMPLES = SAMPLE_RATE * 8  # 8-second window
# Without an explicit latency, parec (on PipeWire) buffers ~2s before handing audio
# over. The ear would then still be reading the tail of Appy's own reply after it
# resumes, and transcribe it as the user.
PAREC_LATENCY_MS = 30
MIC_CHECK_S = 2.0  # how often to look for a mic that has gone or come back
MIC_RETRY_S = 1.0  # wait before reopening when parec ends
MIC_ALIVE_S = 2.0  # audio this recent means the mic is working
MIC_STALL_S = 5.0  # no audio for this long: the stream is stuck, reopen it
PACTL_TIMEOUT_S = 5  # a pactl that hangs mustn't leave him deaf
RIGHT = 1  # the channel of the ReSpeaker that Whisper reads best (docs/hearing-workaround.md)
ASR_FAILS = 3  # this many failed transcriptions in a row: he's as good as deaf

JUNK_PHRASES = {
    "thank you", "thank you.", "thanks for watching", "thanks for watching.",
    "okay", "okay.", "bye", "bye.", "subscribe", "you", "you.",
}


class SmartTurnDetector:
    """Pipecat Smart Turn v3.2 (8MB int8 ONNX on CPU)."""

    def __init__(self):
        model_path = hf_hub_download(
            repo_id="pipecat-ai/smart-turn-v3",
            filename="smart-turn-v3.2-cpu.onnx",
        )
        so = ort.SessionOptions()
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        so.inter_op_num_threads = 1
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

        self.session = ort.InferenceSession(
            model_path, sess_options=so, providers=["CPUExecutionProvider"]
        )
        self.extractor = WhisperFeatureExtractor(chunk_length=8)

    def is_complete(self, audio: np.ndarray) -> tuple[bool, float]:
        # Keep the last 8s; zero-pad at the BEGINNING so speech ends at the right edge
        if len(audio) > SMART_TURN_SAMPLES:
            window = audio[-SMART_TURN_SAMPLES:]
        else:
            window = np.pad(audio, (SMART_TURN_SAMPLES - len(audio), 0), mode="constant")

        features = self.extractor(
            window,
            sampling_rate=SAMPLE_RATE,
            return_tensors="np",
            padding="max_length",
            max_length=SMART_TURN_SAMPLES,
            truncation=True,
            do_normalize=True,
        )["input_features"].astype(np.float32)

        prob = float(self.session.run(None, {"input_features": features})[0][0].item())
        return prob > 0.5, prob


# Whisper's context: names it should expect. Over noise it sometimes just repeats this
# (or the hotwords) back, which is_prompt_echo catches.
WHISPER_PROMPT = "Hey Appy, this is Tudor talking about Dummy, Fifi, Sibiu, Atlas, and Jarvis, and Claude Code."


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def is_prompt_echo(text: str, prompt: str, hotwords: str | None = None) -> bool:
    """Is this transcript just Whisper repeating its prompt or its hotwords (it does that
    when it can't make out the audio)? Three or more words that are a run of the prompt,
    or a run of the hotword list spanning at least two of its names: a single name on its
    own ("The Rolling Stones") is real speech."""
    words = _words(text)
    if len(words) < 3:
        return False
    joined = f" {' '.join(words)} "
    if joined in f" {' '.join(_words(prompt))} ":
        return True
    names = [" ".join(_words(n)) for n in (hotwords or "").split(",")]
    names = [n for n in names if n]
    if not names or joined not in f" {' '.join(names)} ":
        return False
    return not any(joined in f" {n} " for n in names)  # within one name: not an echo


def filter_transcript(text: str) -> str | None:
    """Return the cleaned transcript, or None if it looks like a Whisper hallucination."""
    text = text.strip()
    if len(text) < 2:
        return None

    # Filter repetitive hallucinations
    words = text.lower().replace(".", "").replace(",", "").split()
    if "stop" not in re.findall(r"[a-z]+", text.lower()):  # that one may well be shouted over and over
        if len(words) > 5 and (len(set(words)) / len(words)) < 0.4:
            return None
        if len(words) > 3 and set(words) == {"tudor"}:  # what it makes of a noise: its prompt has the name
            return None

    # Filter classic Whisper silence hallucinations
    if text.lower() in JUNK_PHRASES:
        return None
    return text


def parec_cmd(mic_device: str | None, channels: int = 1) -> list[str]:
    cmd = [
        "parec",
        f"--rate={SAMPLE_RATE}",
        f"--channels={channels}",
        "--format=float32le",
        f"--latency-msec={PAREC_LATENCY_MS}",
        # A name of his own: PipeWire keeps the volume per name, and one kept from somebody's mono
        # "parec" mutes the right channel of a stereo one. So one name for each number of channels too.
        f"--client-name=appy-ear-{channels}",
    ]
    if mic_device:
        cmd.extend(["-d", mic_device])
    return cmd


def _pactl(*args: str) -> None:
    """Change a sound setting; one that can't be changed isn't worth his hearing."""
    try:
        subprocess.run(["pactl", *args], stderr=subprocess.DEVNULL, timeout=PACTL_TIMEOUT_S)
    except Exception as e:
        print(f"[hearing] pactl {args[0]} didn't work: {type(e).__name__}", flush=True)


def mic_channel() -> int:
    """MIC_CHANNEL: which of the ReSpeaker's channels to use, 0 (left) or 1 (right, the default).
    Over music the board leaves too little of Tudor's voice in the left one."""
    value = os.getenv("MIC_CHANNEL", "").strip()
    try:
        return int(value or RIGHT)
    except ValueError:
        print(f"[hearing] MIC_CHANNEL={value!r} isn't a number: using {RIGHT}", flush=True)
        return RIGHT


def over_cap(chunks: int, cap_s: float | None) -> bool:
    """HEARING-WORKAROUND(respeaker): has an utterance of `chunks` reached `cap_s`?"""
    return cap_s is not None and chunks * CHUNK_SIZE / SAMPLE_RATE >= cap_s


class Heard(str):
    """A transcript, plus when its own speech began (time.monotonic, None if unknown), its
    utterance number, and whose voice it was by the sound (whose.py): "tudor", or only "appy" or
    "speakers" (a song), "appy?" if it can't tell but hears nobody else, None if unknown. `ended`: when
    the last of its speech was."""
    whose: str | None = None
    ended: float | None = None

    def __new__(cls, text: str, began: float | None = None, utterance: int | None = None,
                whose: str | None = None, ended: float | None = None):
        heard = super().__new__(cls, text)
        heard.began, heard.utterance, heard.whose, heard.ended = began, utterance, whose, ended
        return heard


class Ear:
    speaking = False  # Tudor is mid-sentence
    _open = None  # (parec, its Mic), swapped as one so the watcher never mixes two up
    _heard_at = -math.inf  # monotonic time of the open mic's last audio
    _opened_at = -math.inf  # monotonic time it was opened
    _asr_failed = 0  # transcriptions failed since the last one that worked
    _proc = None
    _bt_card = None
    # Whether the mic hears Tudor and not Appy himself (main sets it: EchoCancel.active)
    open_while = staticmethod(lambda: False)
    left_open = False  # this turn of Appy's began with the ear open
    stayed_open = False  # the same, kept until the next turn
    # Called with the utterance's number, at most once for each, from the ear's thread, the moment
    # it's sure that Tudor is talking over Appy (main sets it: he pauses, talked_over.py). Only for
    # what tells Tudor's voice from Appy's own: speech alone doesn't, the ear hears him too
    on_over_him: Callable[[int], None] | None = None
    # The same, for each utterance that comes to nothing: no words in it, or cut off
    on_nothing: Callable[[int], None] | None = None
    _gate = threading.Lock()  # pause, resume and an open turn's shutting
    whose = None  # whose.Whose: tells Tudor's voice from what the speakers play (main sets it)
    _told_over = None  # the last utterance it was called for
    _voice_at = None  # monotonic time of the last chunk with speech in it
    _in_his_turn = False  # this utterance began in a turn of Appy's

    _projects: list[str] | tuple = ()  # set_projects

    def __init__(self, on_speech_start=None, on_speech_discarded=None, utterance_cap=None):
        """on_speech_start fires when speech begins; on_speech_discarded fires if that
        speech is then thrown away (too quiet, or filtered as a hallucination).
        utterance_cap() -> seconds or None, asked at each speech start: the longest that
        utterance may run (HEARING-WORKAROUND(respeaker): leaked song vocals)."""
        self.on_speech_start = on_speech_start
        self.on_speech_discarded = on_speech_discarded
        self.utterance_cap = utterance_cap  # HEARING-WORKAROUND(respeaker)
        # Names Whisper should expect (artists, playlists), set once the music library is read
        self.hotwords: str | None = None
        print("[hearing] Loading Silero VAD (ONNX)...", flush=True)
        self.vad = load_silero_vad(onnx=True)

        print("[hearing] Loading Smart Turn v3.2 (CPU)...", flush=True)
        self.turn_detector = SmartTurnDetector()

        self.asr = asr.load()

        self.queue = queue.Queue()
        self._starts: dict[int, float] = {}  # utterance -> began
        self._labels: dict[int, str | None] = {}  # utterance -> Heard.whose
        self._ends: dict[int, float | None] = {}  # utterance -> Heard.ended
        # Bumped at each speech start, so a slow transcription of an earlier utterance
        # can tell that the user has started talking again
        self._utterance = 0
        self.running = False
        self._deaf_until = 0.0  # monotonic time; mic audio before it is thrown away

    def _set_bt_profile(self, profile: str) -> str | None:
        """Flip connected Bluetooth card to HFP or back to A2DP."""
        try:
            out = subprocess.check_output(["pactl", "list", "cards", "short"], text=True,
                                          timeout=PACTL_TIMEOUT_S)
            for line in out.splitlines():
                if "bluez_card." in line:
                    card = line.split()[1]
                    _pactl("set-card-profile", card, profile)
                    return card
        except Exception:
            pass
        return None

    def start(self):
        self.running = True
        threading.Thread(target=self._vad_loop, daemon=True).start()
        threading.Thread(target=self._watch_mic, daemon=True).start()

    def stop(self):
        self.running = False
        if self._proc:
            self._proc.terminate()
        self._restore_bt_profile()

    def _restore_bt_profile(self):
        if self._bt_card:
            _pactl("set-card-profile", self._bt_card, "a2dp-sink")
            self._bt_card = None

    def on_respeaker(self) -> bool:
        """Is the ReSpeaker the mic, with audio arriving and Whisper working?"""
        opened = self._open
        return (opened is not None and opened[1].kind == "respeaker"
                and self._asr_failed < ASR_FAILS
                and time.monotonic() - self._heard_at <= MIC_ALIVE_S)

    def pause(self):
        """A turn of Appy's starts: shut until resume(), or stay open while open_while()."""
        with self._gate:
            self.left_open = self.stayed_open = self.open_while()
            if not self.left_open:
                self._deaf_until = math.inf

    def resume(self, grace: float = 0.0, now: float | None = None):
        """Start listening again, after `grace` seconds (lets the speakers' last
        sound and the room's echo die away first). Still open: nothing to do."""
        with self._gate:
            if not self.left_open or self._deaf_until == math.inf:
                self._deaf_until = (time.monotonic() if now is None else now) + grace
            self.left_open = False

    @property
    def hears_appy(self) -> bool:
        """In a turn of Appy's (or just after): is the ear open, and was it throughout?"""
        return self.stayed_open and time.monotonic() >= self._deaf_until

    def is_deaf(self, now: float | None = None) -> bool:
        if self.left_open:
            with self._gate:
                if self.left_open and not self.open_while():
                    self._deaf_until = math.inf  # shut after all, for the rest of the turn
        return (time.monotonic() if now is None else now) < self._deaf_until

    def _vad_loop(self):
        """Listen on the best mic; when its parec ends (unplugged, or the watcher switching),
        pick again."""
        while self.running:
            try:
                self._listen_on(mic.pick(mic.list_sources(), os.getenv("MIC_DEVICE") or None))
            except Exception as e:  # one error mustn't leave him deaf for good
                print(f"[hearing] listening failed, trying again: {type(e).__name__}: {e}", flush=True)
            if self.running:
                time.sleep(MIC_RETRY_S)

    def _watch_mic(self):
        while self.running:
            time.sleep(MIC_CHECK_S)
            try:
                self._check_mic()
            except Exception as e:
                print(f"[hearing] mic check failed: {e}", flush=True)

    def _check_mic(self):
        """End the open parec if there's a mic to switch to (PipeWire may move it to another
        mic instead of ending it, so an unplug only shows in the list), or if it's stuck."""
        opened = self._open
        if opened is None:
            return
        proc, current = opened
        sources = mic.list_sources()
        quiet = time.monotonic() - max(self._heard_at, self._opened_at)
        if quiet > MIC_STALL_S and mic.listed(current, sources):
            print("[hearing] the mic is there but sends no audio: reopening it", flush=True)
            proc.terminate()
            return
        if mic.better(current, sources, os.getenv("MIC_DEVICE") or None) is None:
            return
        if self.speaking and not mic.gone(current, sources):
            return  # let him finish the sentence
        proc.terminate()  # the one judged, even if another has been opened since

    def _ask_whose(self, what: str, *args):
        """`self.whose`'s answer, or None. An error there costs the labels, never his hearing."""
        if self.whose is None:
            return None
        try:
            return getattr(self.whose, what)(*args)
        except Exception as e:
            print(f"[hearing] can't tell whose voice it is any more: {type(e).__name__}: {e}", flush=True)
            self.whose = None
            return None

    def _tell_over_him(self):
        """Tudor is talking while Appy is: say so, once an utterance."""
        if not (self.whose is not None and self.whose.sure and self.left_open and self.on_over_him
                and self._told_over != self._utterance):
            return
        self._told_over = self._utterance
        try:
            self.on_over_him(self._utterance)
            # what made it sure, for when it was his own voice after all
            _, voice, excess, match, pitch, _ = self.whose.seen
            print(f"[whose] over me: voice {voice:.2f}, {excess:.1f} dB more than what's played, like it {match:.2f}, "
                  f"pitch {pitch:.2f}", flush=True)
        except Exception as e:
            print(f"[hearing] on_over_him failed: {type(e).__name__}: {e}", flush=True)

    def _sees_tudor(self) -> bool:
        """Does the sound say he's talking, whatever the VAD says? Over a song that misses whole lines
        of his, which Whisper reads well."""
        return self.whose is not None and bool(self.whose.person if self.speaking else self.whose.talking)

    def _label_line(self):
        """Whose the utterance that just ended was, for its Heard."""
        for old in [u for u in list(self._labels) if u < self._utterance - 20]:
            self._labels.pop(old, None)  # ones never transcribed
            self._ends.pop(old, None)
        self._ends[self._utterance] = self._voice_at
        talking = self._in_his_turn or self.left_open
        label = self._labels[self._utterance] = self._ask_whose("label", talking)
        if talking and label in (None, "appy?") and (why := getattr(self.whose, "why", None)):
            print(f"[whose] not sure{' (nobody else, though)' if label else ''}: {why}", flush=True)

    def _listen_on(self, current: mic.Mic):
        """Hear from `current` until its parec ends."""
        ring_buffer = collections.deque(maxlen=15)  # ~480ms pre-roll
        buffer = []
        self.speaking = False
        speech_chunks = 0
        silence_chunks = 0
        checked_pause = False
        cap = None  # HEARING-WORKAROUND(respeaker): this utterance's length limit

        # 200ms pause -> ask Smart Turn; 2.0s pause -> force-close fallback
        smart_turn_chunks = int((SAMPLE_RATE / CHUNK_SIZE) * 0.20)
        max_silence_chunks = int((SAMPLE_RATE / CHUNK_SIZE) * 2.0)

        device = current.device
        print(f"[hearing] Using mic: {device or 'the default'} ({current.kind})", flush=True)
        if current.kind != "bluetooth":
            self._restore_bt_profile()  # moved off the headset: give it its sound back
        if device:
            _pactl("set-source-mute", device, "0")

        channel = mic_channel()
        chunk_bytes = CHUNK_SIZE * 4 * current.channels  # 512 float32 samples a channel
        self._heard_at, self._opened_at = -math.inf, time.monotonic()
        self._ask_whose("restart")
        proc = self._proc = subprocess.Popen(
            parec_cmd(device, current.channels), stdout=subprocess.PIPE)
        try:
            self._open = (proc, current)
            if device and "bluez_input." in device:
                self._bt_card = self._set_bt_profile("headset-head-unit")
            while self.running:
                raw = proc.stdout.read(chunk_bytes)
                if len(raw) < chunk_bytes:
                    break
                self._heard_at = time.monotonic()
                audio_np = mic.one_channel(raw, current.channels, channel)
                other = mic.other_channel(raw, current.channels, channel)
                if self.is_deaf():
                    self._ask_whose("heard", audio_np, other, None, self._heard_at)  # it counts samples
                    ring_buffer.clear()  # no pre-roll from before the pause
                    if self.speaking:
                        self._nothing(self._utterance)
                    if self.speaking and self.stayed_open and self.on_speech_discarded:
                        self.on_speech_discarded()  # cut off mid-turn: no new turn resets the UI
                    self.speaking = False
                    speech_chunks = 0
                    silence_chunks = 0
                    checked_pause = False
                    buffer.clear()
                    continue

                ring_buffer.append(audio_np)

                speech_prob = self.vad(
                    torch.from_numpy(audio_np), SAMPLE_RATE
                ).item()
                self._ask_whose("heard", audio_np, other, speech_prob, self._heard_at)
                if self.speaking:
                    self._tell_over_him()

                seen = self._sees_tudor()
                if speech_prob > 0.45 or seen:
                    self._voice_at = self._heard_at
                    if not self.speaking:
                        speech_chunks += 3 if seen else 1  # `seen` is over several chunks already
                        if speech_chunks >= 3:  # ~96ms sustained speech
                            self.speaking = True
                            silence_chunks = 0
                            checked_pause = False
                            buffer = list(ring_buffer)
                            self._utterance += 1
                            # when this one began, for Heard
                            self._starts[self._utterance] = time.monotonic()
                            for old in [u for u in list(self._starts) if u < self._utterance - 20]:
                                del self._starts[old]  # ones never transcribed (too short)
                            self._in_his_turn = self.left_open
                            self._ask_whose("begin")
                            cap = self.utterance_cap() if self.utterance_cap else None
                            if self.on_speech_start:
                                self.on_speech_start()
                    else:
                        buffer.append(audio_np)
                        silence_chunks = 0
                        checked_pause = False
                else:
                    speech_chunks = 0
                    if self.speaking:
                        buffer.append(audio_np)
                        silence_chunks += 1

                        should_finish = False
                        if silence_chunks >= smart_turn_chunks and not checked_pause:
                            checked_pause = True
                            t0 = time.monotonic()
                            complete, prob = self.turn_detector.is_complete(
                                np.concatenate(buffer)
                            )
                            dt_ms = (time.monotonic() - t0) * 1000
                            if complete:
                                print(
                                    f"[turn: {dt_ms:.0f}ms, p={prob:.2f}] ",
                                    end="",
                                    flush=True,
                                )
                                should_finish = True
                        elif silence_chunks >= max_silence_chunks:
                            # Smart Turn said "not yet" at 200ms; if this shows up often
                            # for finished sentences, the 2s wait is worth tuning
                            print("[turn: no end detected, 2s fallback] ", end="", flush=True)
                            should_finish = True

                        if should_finish:
                            self.speaking = False
                            silence_chunks = 0
                            checked_pause = False
                            full_audio = np.concatenate(buffer)
                            buffer = []
                            self._label_line()
                            threading.Thread(
                                target=self._transcribe,
                                args=(full_audio, self._utterance),
                                daemon=True,
                            ).start()

                # HEARING-WORKAROUND(respeaker): song vocals leaking into the mic can
                # hide the pause that ends a turn; close it at the cap instead
                if self.speaking and over_cap(len(buffer), cap):
                    print(f"[turn: {cap:.0f}s cap (music)] ", end="", flush=True)
                    self.speaking = False
                    silence_chunks = 0
                    checked_pause = False
                    full_audio = np.concatenate(buffer)
                    buffer = []
                    self._label_line()
                    threading.Thread(
                        target=self._transcribe,
                        args=(full_audio, self._utterance),
                        daemon=True,
                    ).start()
        finally:
            proc.terminate()  # first: whatever fails below, no parec stays behind
            self._open = None
            self._heard_at = -math.inf
            self.is_deaf()  # an open turn shuts now, also if the mic is back in a moment
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
            if self.speaking:  # the mic went mid-sentence: throw the half of it away
                self.speaking = False
                self._nothing(self._utterance)
                if self.running and self.on_speech_discarded:
                    self.on_speech_discarded()

    def _transcribe(self, audio_array: np.ndarray, utterance: int):
        try:
            text = self._recognize(audio_array)
        except Exception as e:
            print(f"[hearing] transcription failed: {e}", flush=True)
            text = None
            self._asr_failed += 1
            if self._asr_failed == ASR_FAILS:
                print(f"[hearing] that's {ASR_FAILS} in a row: not hearing until one works", flush=True)
        began = getattr(self, "_starts", {}).pop(utterance, None)
        whose = getattr(self, "_labels", {}).pop(utterance, None)
        ended = getattr(self, "_ends", {}).pop(utterance, None)
        if text is not None:
            self.queue.put(Heard(text, began, utterance, whose, ended))
            return
        self._nothing(utterance)
        # Only reset the UI if nobody has started speaking since this utterance;
        # otherwise we'd knock a live "listening" state back to idle.
        if utterance == self._utterance and self.on_speech_discarded:
            self.on_speech_discarded()

    def _nothing(self, utterance: int) -> None:
        if self.on_nothing:
            self.on_nothing(utterance)

    def set_hotwords(self, hotwords: str | None) -> None:
        """Bias Whisper towards these names (comma-separated), e.g. Tudor's artists."""
        self.hotwords = hotwords or None

    def set_projects(self, projects: list[str]) -> None:
        """The titles of Tudor's projects, for a recogniser that gains by them; they'd make Whisper
        worse. "Shaky: the robot arm" is called Shaky."""
        short = (re.split(r"\s*[:(,\u2013\u2014]|\s-\s", title)[0].strip() for title in projects)
        self._projects = [name for name in short if name]

    def _recognize(self, audio_array: np.ndarray) -> str | None:
        if np.abs(audio_array).mean() < 0.004:
            return None

        t0 = time.monotonic()
        prompted = getattr(self.asr, "prompted", True)  # Whisper, and not Cohere (asr.py)
        expected = [self.hotwords] if self.hotwords else []
        if not prompted:
            expected += self._projects
        segments, _ = self.asr.transcribe(
            audio_array,
            language="en",
            beam_size=3,
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
            log_prob_threshold=-1.0,
            initial_prompt=WHISPER_PROMPT,
            hotwords=", ".join(expected) or None,
        )
        text = filter_transcript(" ".join(s.text.strip() for s in segments))
        self._asr_failed = 0
        if (text is not None and prompted
                and is_prompt_echo(text, WHISPER_PROMPT, self.hotwords)):
            print(f"[hearing] dropped a prompt echo: {text!r}", flush=True)
            text = None
        # after Whisper, not before: a "stop" is never thrown away, whatever it sounds like
        if text is not None and "stop" not in text.lower() and is_fifi(audio_array):
            print(f"[hearing] that was Fifi: {text!r}", flush=True)
            text = None
        dt_ms = (time.monotonic() - t0) * 1000
        if text is not None:
            text = names.as_meant(text)
            print(f"[stt: {dt_ms:.0f}ms]")
        return text

    @property
    def utterance(self) -> int:
        """How many utterances have begun so far."""
        return self._utterance

    def listen(self) -> str | None:
        try:
            text = self.queue.get()
            print(f"You: {text}")
            return text
        except KeyboardInterrupt:
            return None