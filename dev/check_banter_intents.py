"""Live check of the banter intent classifier (robots/tone.py) against the real model: real lines of
Appy's about Dummy, each with what Appy was answering and the intent it should go to Dummy as.
Prints each verdict and its time, then the score. Rerun it after touching the prompt.

    .venv/bin/python dev/check_banter_intents.py            # .env here, else ~/dev/appy-main/.env

Cases from the live session of 18 Dec (the first nine went as praise, plain talk, or not at all with
the patterns alone), and a few controls, judged by Tudor's line of 19 Dec: a grudging tone around
real praise is praise, a compliment cut down or said down to him ("the little guy") is a dig. The
four "none"s come from turns that aren't about Dummy, which never reach the model in production
(Robots only judges lines on turns about him); they stay here as a check of about_dummy.
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from agent import model_client  # noqa: E402
from robots.tone import IntentClassifier  # noqa: E402

R = "[robot] Dummy just reacted to you"
CASES = [  # (what Appy was answering, Appy's line, the intent it should go as)
    ("dummy's a great member of the lab isn't he?",
     "He's certainly energetic, but let's not forget he's mostly just a very expensive paperweight with an attitude.",
     "appy_tease"),
    (R, "Don't give me that look, Dummy. You know you're just a glorified paperweight with a tilt function.",
     "appy_tease"),
    # a grudging tone around real praise is praise (Tudor, 19 Dec)
    (R, "Fine, Dummy, you've got some personality. Just don't let it go to your head.", "appy_praise"),
    (R, "Careful, boss, or he'll start thinking he's actually useful.", "appy_tease"),
    (R, "Don't act like you understand me, Dummy. You're just a collection of servos and attitude.", "appy_tease"),
    ("[robot] Dummy finished: put it down",
     "He's put it down. He's acting like he just completed a complex mission instead of just letting go of a pen.",
     "appy_tease"),
    ("[robot] Dummy finished: going to the start pose",
     "He's back in his starting pose. He looks like he's waiting for a treat now.", "appy_tease"),
    ("[robot] Dummy finished: pick up the pen",
     "He's got it. Looks like the golden retriever finally found something to fetch.", "appy_tease"),
    ("[robot] Dummy finished: pick up the pen",
     "He's got it. I guess the little guy actually has some coordination after all.", "appy_tease"),
    (R, "Nice work, Dummy. That was a clean pick.", "appy_praise"),
    (R, "Thanks, Dummy.", "appy_praise"),
    ("what's Dummy doing?", "He's at his perch, sir, watching the desk.", "appy_about"),
    ("what's the weather?", "Sunny, 12 degrees, sir.", "none"),
    ("[presence] Tudor is back at the desk after 3 min at the corner",
     "It's good to have you back at the desk. Want me to open up any of the project notes, like Fifi or Dummy?",
     "none"),
    # borderline
    ("turn chatty mode on", "Chatty mode is active, boss. I'll be ready to spar with Dummy if he starts acting up.",
     "none"),
    ("[presence] devices idle",
     "It's just Dummy and the USB ports running at the workbench. Should I shut them down?", "none"),
    # "the little guy" talks down to him: a dig (Tudor, 19 Dec)
    ("[robot] Dummy finished: put it down", "He's put it down. Mission accomplished for the little guy.",
     "appy_tease"),
]


def main() -> int:
    env = ROOT / ".env"
    load_dotenv(env if env.exists() else Path.home() / "dev/appy-main/.env")
    client = model_client(base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                          api_key=os.getenv("API_KEY", "ollama"))
    classify = IntentClassifier.build(client, os.getenv("MODEL", "google/gemma-4-26b-a4b"))
    right = 0
    for context, line, want in CASES:
        t = time.monotonic()
        got = classify(line, context)
        right += got == want
        print(f"{'ok' if got == want else 'XX'} {time.monotonic() - t:4.1f}s  want {want:11}  got {got!s:11}  {line[:70]}")
    print(f"\n{right}/{len(CASES)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
