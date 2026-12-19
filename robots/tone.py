"""What one of Appy's lines is to Dummy, judged by the model: a dig, praise, plain talk, or not about him.

robots/banter.py used to decide this with regexes alone (_TEASE, _PRAISE). They only know the
phrasings someone has already written down, and Gemma keeps coming up with new ones (live 18 Dec:
"you're just a collection of servos and attitude" went as praise, so Dummy bounced, pleased, and
his grudge fell). Now a small JSON side call judges each line about him, in its context; the
regexes are the fallback for when the model doesn't answer in time.

Off the turn's thread: Robots sends Appy's lines to Dummy from a background worker, so this call
never holds a turn up.
"""
from typing import Callable

from taste.llm import JsonLLM

TIMEOUT_S = 8.0
MAX_TOKENS = 60

# The verdicts. None from the classifier means it couldn't tell (the caller falls back to the regexes)
TEASE, PRAISE, ABOUT, NOT_ABOUT = "appy_tease", "appy_praise", "appy_about", "none"

SCHEMA = {
    "type": "object",
    "properties": {
        "about_dummy": {"type": "boolean"},
        "put_down": {"type": "boolean"},
        "compliment_or_thanks": {"type": "boolean"},
    },
    "required": ["about_dummy", "put_down", "compliment_or_thanks"],
    "additionalProperties": False,
}

PROMPT = """Appy is a sardonic voice assistant in Tudor's lab. Dummy is the robot arm on the workbench. \
Appy and Dummy tease each other like friends. Answer three questions about the line Appy just said.

about_dummy: is the line's point Dummy himself (talking to him, or commenting on him, what he did \
or what he's like)? "He", "him" or "the little guy" can mean Dummy when the context is about him. \
false when the line is to Tudor about something else and only names Dummy along the way: a list of \
projects or devices, which things are switched on, an offer to turn things off, a mode or setting \
being changed, a plan for later.

put_down: does the line mock, belittle or patronise Dummy? Sarcasm, calling him a pet or a piece of \
junk, saying he only thinks he's clever or useful, or a compliment that is cut down or has a jab \
attached all count. Cut down means limited: only sometimes, only almost, only for a robot, only on a \
technicality ("occasionally sound", "smart when he wants to be", "almost useful", "technically \
impressive", "not bad for a pile of servos"), or said down to him ("a good little arm"). A grudging \
tone alone is not a put-down: "Fine, I'll admit...", "actually", "after all", "better than I gave you \
credit for" or "don't let it go to your head" around a real compliment is Appy's way of praising him. \
When unsure, it's a put-down.

compliment_or_thanks: does the line compliment or thank Dummy and mean it, even if Appy says it \
grudgingly?

Examples (context -> line: about_dummy, put_down, compliment_or_thanks):
- [robot] Dummy finished a pick -> "He managed it. Even a broken clock is right twice a day.": true, true, false
- Tudor: is the arm ok? -> "He's fine, sir, resting at his perch.": true, false, false
- [robot] Dummy waved at you -> "Cheers, Dummy, very kind.": true, false, true
- [robot] Dummy bowed at you -> "Lovely bow, Dummy. Shame about the rest of you.": true, true, true
- [robot] Dummy nodded at you -> "Fine, I'll admit that was a decent pick. Don't let it go to your head.": true, false, true
- [robot] Dummy nodded at you -> "Alright, your reflexes are quick for a pile of servos.": true, true, false
- Tudor: what's on at the bench? -> "The lamp, the iron and Dummy, sir. Want them off?": false, false, false
- Tudor: open my notes -> "Opening the notes for fifi and Dummy now.": false, false, false

{context}Appy's line: {line}"""


class IntentClassifier:
    """`classify(line, context)` -> TEASE, PRAISE, ABOUT, NOT_ABOUT, or None when the model didn't
    answer (an error, a timeout, a reply off the schema). `llm` is a taste.llm.JsonLLM."""

    def __init__(self, llm, timeout: float = TIMEOUT_S, log: Callable[[str], None] = print):
        self.llm, self.timeout, self.log = llm, timeout, log

    @classmethod
    def build(cls, client, model: str) -> "IntentClassifier":
        """On `client` (main.py's OpenAI client), asked once: its 2 retries made the 8 s timeout ~25 s
        live (look.py does the same)."""
        return cls(JsonLLM(client.with_options(max_retries=0), model, max_tokens=MAX_TOKENS))

    def __call__(self, line: str, context: str = "") -> str | None:
        line = (line or "").strip()
        if not line:
            return None
        ctx = f"What Appy was answering: {context.strip()}\n" if (context or "").strip() else ""
        try:
            got = self.llm.complete_json(PROMPT.format(context=ctx, line=line), SCHEMA,
                                         timeout=self.timeout)
        except Exception as e:  # the regexes take over
            self.log(f"[robots] intent classifier failed ({type(e).__name__}: {e}); using the patterns")
            return None
        about, jab, kind = (got.get(k) for k in ("about_dummy", "put_down", "compliment_or_thanks"))
        if not all(isinstance(x, bool) for x in (about, jab, kind)):
            self.log(f"[robots] intent classifier answered off the schema: {got!r}; using the patterns")
            return None
        if not about:
            return NOT_ABOUT
        # a jab wins over a compliment: "nice bow, shame about the rest of you" is a dig, never praise
        return TEASE if jab else PRAISE if kind else ABOUT
