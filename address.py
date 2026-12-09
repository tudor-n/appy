"""When Appy calls Tudor "sir" or "boss": chosen here, in code, and told to the model as a note after
his message (like a greeting seed; agent.run_turn's `hint`, taken out of the history after the turn).

Prompt wording didn't hold it (QA 9 Dec): "roughly 2 in 5 turns" gave 54-68% ("Good evening, sir"
every greeting), "sir about 1 in 4" gave 0%, "now and then" gave 0%. Tudor wants it sometimes."""
import random

RATE = 0.25  # of the turns that may have one (not right after one): about 1 reply in 5 in all
TITLES = ("sir", "sir", "sir", "boss")  # mostly sir


def note(title: str) -> str:
    return f'[Call him "{title}" once in this reply, where it fits naturally.]'


def join(*parts: str) -> str:
    """The hint for a turn: its non-empty parts (a greeting seed, an address note) as paragraphs."""
    return "\n\n".join(p for p in parts if p)


class Address:
    def __init__(self, rate: float = RATE, rng: random.Random | None = None):
        self._rate, self._rng = rate, rng or random.Random()
        self._last = False

    def pick(self, mode: str) -> str:
        """The note for this turn, or "": never in focus mode, never two replies in a row."""
        if mode != "banter" or self._last:
            self._last = False
            return ""
        self._last = self._rng.random() < self._rate
        return note(self._rng.choice(TITLES)) if self._last else ""
