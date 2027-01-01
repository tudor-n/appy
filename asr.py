"""What turns Tudor's voice into words. APPY_ASR picks it:

- cohere (the default): Cohere Transcribe 2, 2B parameters, on the graphics card (about 4.7 GB);
- whisper: Whisper as before (WHISPER_MODEL, WHISPER_DEVICE, WHISPER_COMPUTE). Also what he falls back
  to when the other can't load, so he's never deaf for it.

Measured 31 Dec 2026 on 55 recorded lines of Tudor's, most of them over Appy's voice or a song, the
ReSpeaker's right channel: Whisper turbo with its prompt and the music names had 21.9 % of the words
wrong in 277 ms, Cohere 12.7 % in about 100. On silence and noise Whisper wrote its own prompt or "Thank
you.", Cohere nothing. The 40 names from the music library made Whisper worse here (15.2 % without them).

Cohere takes no prompt, so on its own it hears "Happy" for Appy. Nudge leans it towards the words it will
hear here. 1 Jan 2027, 36 lines Tudor read out with nothing playing: Whisper 20 right, Cohere 24, Cohere
with Nudge 31 (some of its words were picked after seeing the misses), in about 125 ms; the 55 older lines and 60 spoken by a voice model ("I'm happy with...",
"The disc is full") were no worse for it. Its prompt has a place for context, but the model wasn't made for
it: with a long list there it wrote nonsense.
"""
import os
import threading
from types import SimpleNamespace

import numpy as np

RATE = 16000
COHERE = "CohereLabs/cohere-transcribe-2.0"
MOST_TOKENS = 256  # of one line
BEAMS = 4  # readings of a line kept side by side: a nudged word can still lose to what follows
NUDGE = 3.0  # how much likelier (log) each piece of a known word gets; with 6, lines came out as loops
PLAUSIBLE = 5.0  # only where the model itself gives the piece at least e^-5

NAMES = ("Appy", "Dummy", "Fifi")
THINGS = ("desk", "dock", "lamp", "LEDs", "journal entry", "Claude Code", "DOF")
COMMANDS = (*(f"Appy, {verb}" for verb in (
    "play", "stop", "open", "close", "turn", "add", "what's", "how", "can", "tell", "start", "skip", "pause",
    "hold", "put", "show", "set", "remove")), "Good night, Appy",
    *(f"{verb} {robot} {way}" for robot in ("Dummy", "Fifi") for verb in ("turn", "shut", "Turn", "Shut")
      for way in ("on", "off")))


class Nudge:
    """A logits processor: makes the pieces of `phrases` likelier, where they're already plausible.
    `pieces` turns a phrase into token ids; the line's own tokens begin at `start`."""

    def __init__(self, pieces, phrases, start: int):
        self._start = start
        self._tree = {}
        for phrase in phrases:
            node = self._tree
            for token in pieces(phrase):
                node = node.setdefault(token, {})
            node[None] = {}  # a phrase ends here

    def _place(self, tokens: list[int]) -> tuple[dict, int]:
        """Where in the tree a line that ends in `tokens` is, and how many pieces deep."""
        node, deep = self._tree, 0
        for token in tokens:
            if token in node:
                node, deep = node[token], deep + 1
            elif token in self._tree:
                node, deep = self._tree[token], 1
            else:
                node, deep = self._tree, 0
            if None in node:  # said in full: that bonus stays, and only a longer phrase goes on
                node, deep = {t: n for t, n in node.items() if t is not None} or self._tree, 0
        return node, deep

    def __call__(self, ids, scores):
        out = scores.clone()
        rows = scores.tolist()
        for i, line in enumerate(ids[:, self._start:].tolist()):
            node, deep = self._place(line)
            if deep:
                out[i] -= NUDGE * deep  # the phrase is left unfinished: take its bonus back
            for token in self._tree.keys() - set(line):  # a word is nudged once a line, or it loops
                if rows[i][token] > -PLAUSIBLE:
                    out[i, token] += NUDGE
            if node is not self._tree:
                for token in node:
                    if token is not None:
                        likely = rows[i][token] > -PLAUSIBLE - NUDGE
                        out[i, token] = rows[i][token] + (NUDGE if likely else 0)
        return out


class Cohere:
    prompted = False  # it's given no text, so it can't repeat any (hearing.is_prompt_echo)

    def __init__(self):
        import torch
        from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor
        if not torch.cuda.is_available():
            raise RuntimeError("no graphics card")
        # cuDNN takes over Ctrl+C while it compiles, and hands it back so that it no longer wakes a main
        # loop that waits: Appy couldn't be quit (rig, 31 Dec). Without it this model is no slower
        torch.backends.cudnn.enabled = False
        self._torch = torch
        self._processor = AutoProcessor.from_pretrained(COHERE)
        self._model = AutoModelForSpeechSeq2Seq.from_pretrained(COHERE, dtype=torch.float16).to("cuda").eval()
        self._model.generation_config.max_length = None  # MOST_TOKENS decides; both is a warning a line
        self._lock = threading.Lock()  # each line has a thread of its own, the model is one
        self.transcribe(np.zeros(RATE, np.float32))  # the first one takes a second: now, not on his first line

    def transcribe(self, audio: np.ndarray, hotwords: str | None = None, **_whispers) -> tuple[list, None]:
        """As WhisperModel.transcribe: (segments, info). Of its settings only `hotwords` (names with
        commas between them) does anything here."""
        more = [name for word in (hotwords or "").split(",") if (name := word.strip())]
        with self._lock:
            text = self._hear(audio, [*COMMANDS, *NAMES, *THINGS, *more]).strip()
        return ([SimpleNamespace(text=text)] if text else []), None

    def _pieces(self, phrase: str) -> list[int]:
        return self._processor.tokenizer(phrase, add_special_tokens=False).input_ids

    def _hear(self, audio: np.ndarray, phrases: list[str]) -> str:
        # clean: without his "uh"
        asked = self._processor.apply_transcription_request(audio, language="en", transcript_mode="clean")
        chunks = asked["audio_chunk_index"]
        nudge = Nudge(self._pieces, phrases, asked["decoder_input_ids"].shape[1])
        with self._torch.inference_mode():
            out = self._model.generate(**asked.to("cuda", dtype=self._model.dtype), max_new_tokens=MOST_TOKENS,
                                       num_beams=BEAMS, logits_processor=[nudge])
        return self._processor.decode(out, skip_special_tokens=True, audio_chunk_index=chunks)[0]


def _whisper():
    from faster_whisper import WhisperModel
    model, device = os.getenv("WHISPER_MODEL", "turbo"), os.getenv("WHISPER_DEVICE", "cuda")
    print(f"[hearing] Loading Whisper ({model}) on {device}...", flush=True)
    return WhisperModel(model, device=device, compute_type=os.getenv("WHISPER_COMPUTE", "float16"))


def load(cohere=Cohere, whisper=_whisper):
    """The one APPY_ASR names, or Whisper if that can't be had."""
    wanted = os.getenv("APPY_ASR", "").strip().lower() or "cohere"
    if wanted not in ("cohere", "whisper"):
        print(f"[hearing] APPY_ASR={wanted!r} isn't cohere or whisper: using cohere", flush=True)
        wanted = "cohere"
    if wanted == "cohere":
        print("[hearing] Loading Cohere Transcribe 2...", flush=True)
        try:
            return cohere()
        except Exception as e:
            print(f"[hearing] Cohere Transcribe can't be used, so Whisper: {type(e).__name__}: {e}", flush=True)
    return whisper()
