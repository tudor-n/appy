"""Live check: does Appy repeat his lines to Dummy? Replays a real session log against the real model:
the history up to --upto as it was, then each later robot prompt (a rally answer or a spar) asked
again, with Appy's prompt and sampling, twice: with the hint as it was before fix/dummy-repeats and
with the "not these" list (Robots._not_these, fed what he said). Each new line goes into the history,
as live. Counts a line that says again (or nearly, difflib >= 0.8) one already in the history.

Live, 19 Dec (logs/2026-12-19_135831.jsonl): the copying feeds itself. From seq ~63 almost every
"a real compliment" prompt got "I'll give him credit, he certainly has more personality than most of
the hardware in this lab." or "I'll admit, his logic is actually pretty sharp for a glorified
paperweight.". A replay from an empty history doesn't show it: start once the loop has formed.

    .venv/bin/python dev/check_dummy_repeats.py LOG [--upto 65 80] [--keep 6 10] [--runs 3]
    .venv/bin/python dev/check_dummy_repeats.py LOG --tricks [--runs 3]

--keep: the list's length (SAID_KEEP) to try. "to him": the share of lines said to Dummy ("you",
"Dummy,"), not about him: the list mustn't turn the spar into talk about him.

--tricks: the trick offer instead. Each of Tudor's banter turns naming Dummy is asked again on its
own, on the history as it was: with #95's offer (all three tricks, every turn) and no list, then with
the new one (one trick, never the last, on OWN_OFFER_CHANCE of turns) and the list. Counts replies
that boss him into a trick, and the most common trick sentence.

Uses .env and prompt.txt here, else ~/dev/appy-main. Talks to the same LM Studio as a running Appy.
"""
import argparse
import collections
import difflib
import io
import json
import os
import re
import sys
import random
import time
from collections import deque
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
MAIN = Path.home() / "dev" / "appy-main"

from dotenv import load_dotenv  # noqa: E402

from agent import model_client  # noqa: E402
from robots import SAID_KEEP, Robots  # noqa: E402
from robots.banter import HINT, Banter, gesture_order  # noqa: E402
from robots.fifi import Fifi  # noqa: E402
from robots.router import names_robot  # noqa: E402
from streaming import HiddenChannelFilter  # noqa: E402
from tests.test_robots_rally import Link  # noqa: E402
from tests.test_robots_wiring import FakeDummy  # noqa: E402

RALLY = "[robot] Dummy just "
SPAR = "[robot] It's gone quiet between you and Dummy"
# the framing each kind of turn got before the fix (robots.Robots.hint)
FRAMING = {RALLY: " You two are going at it: answer him back, in character.",
           SPAR: " It's gone quiet between you two: start something with him, in character."}
_TAG = re.compile(r"^\s*\[[a-z]+\]\s*", re.IGNORECASE)
_TO_HIM = re.compile(r"\b(?:you|your|you're|yourself)\b|^dummy\b|\bdummy[,!?]", re.IGNORECASE)
# robots/banter.py's OWN_HINT before fix/dummy-repeats (#95): all three tricks, on every turn
OLD_OWN_HINT = (" If it fits, boss him into a trick, as a joke, said to him in your reply: \"Dummy, wave\", "
                "\"Dummy, take a bow\" or \"Dummy, dance\" (not with the dummy tool). He may refuse if he's "
                "sulking.")
TUDOR_BANTER = (34, 38, 42, 50, 56, 64, 72)  # 19 Dec's turns naming Dummy that weren't a request to him


def kind(text: str) -> str | None:
    return next((k for k in FRAMING if text.startswith(k)), None)


def load(path: Path) -> list[tuple[int, str, str, str]]:
    """(seq, role, text, source) for each user and assistant line, in order."""
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        e = json.loads(raw)
        if e.get("type") in ("user", "assistant") and e.get("text"):
            out.append((e["seq"], e["type"], e["text"], e.get("source", "")))
    return out


def about_dummy(user: str, source: str) -> bool:
    """A turn whose answer Robots would remember: a rally or spar, or Tudor's line naming Dummy."""
    return kind(user) is not None or (source == "text" and names_robot(user) == "dummy")


def reply(client, model, system, history, text, hint) -> str:
    msgs = [{"role": "system", "content": system}] + history + [
        {"role": "user", "content": text + "\n\n" + hint}]
    # as Agent's turns: reasoning off, its sampling; a reply LM Studio files as reasoning_content
    # (Gemma opening a broken channel marker) is the reply, as agent.py takes it
    out = client.chat.completions.create(model=model, messages=msgs, temperature=float(
        os.getenv("TEMPERATURE", "0.6")), presence_penalty=0.3, reasoning_effort="none", max_tokens=300)
    msg = out.choices[0].message
    text = HiddenChannelFilter().feed(msg.content or getattr(msg, "reasoning_content", None) or "")
    line = _TAG.sub("", text.strip()).strip()
    if not line:
        raise SystemExit(f"empty reply from the model (finish: {out.choices[0].finish_reason})")
    return line


def key(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9' ]", " ", s.lower()).split())


def repeat_of(line: str, earlier: list[str]) -> str:
    """"SAME", "NEAR" or "" against Appy's earlier lines."""
    k = key(line)
    if any(k == key(e) for e in earlier):
        return "SAME"
    if any(difflib.SequenceMatcher(None, k, key(e)).ratio() >= 0.8 for e in earlier):
        return "NEAR"
    return ""


def session(client, model, system, lines, upto: int, listed: bool, keep: int = SAID_KEEP) -> list[tuple[str, str]]:
    history, said, last_user = [], [], ("", "")
    r = Robots(None, Fifi(None), lambda: "banter", lambda t: None)
    r.said = deque(maxlen=keep)  # --keep, else SAID_KEEP
    asked = []
    for seq, role, text, source in lines:
        if seq <= upto:
            history.append({"role": role, "content": text})
            if role == "user":
                last_user = (text, source)
            elif about_dummy(*last_user):
                with redirect_stdout(io.StringIO()):
                    r._remember(text)
                said.append(text)
            elif role == "assistant":
                said.append(text)
        elif role == "user" and kind(text):
            asked.append(text)
    out = []
    for text in asked:
        hint = HINT + FRAMING[kind(text)] + (r._not_these() if listed else "")
        line = reply(client, model, system, history, text, hint)
        out.append((line, repeat_of(line, said)))
        r._remember(line)
        said.append(line)
        history += [{"role": "user", "content": text}, {"role": "assistant", "content": line}]
    return out


def tricks(client, model, system, lines, runs: int) -> None:
    """--tricks: #95's offer against the new one, on Tudor's banter turns about Dummy."""
    stats = {}
    for new in (False, True):
        got = []
        for run in range(runs):
            banter = Banter(rng=random.Random(run))
            r = Robots(None, Fifi(None), lambda: "banter", lambda t: None)
            for seq in TUDOR_BANTER:
                history = [{"role": ro, "content": t} for q, ro, t, _ in lines if q < seq]
                text = next(t for q, ro, t, _ in lines if q == seq and ro == "user")
                if new:
                    hint = banter.hint() + r._not_these()
                else:
                    hint = HINT + " A light dig at him is fine." + OLD_OWN_HINT
                line = reply(client, model, system, history, text, hint)
                got.append(line)
                r._remember(line)
        name = "new offer + list" if new else "#95's offer"
        print(f"\n=== {name}: {len(got)} replies")
        for line in got:
            print(f"  {'TRICK ' if gesture_order(line) else '      '}{line}")
        sentences = collections.Counter(
            key(sent) for line in got for sent in re.split(r"(?<=[.!?])\s+", line) if gesture_order(sent))
        stats[new] = (len(got), sum(bool(gesture_order(x)) for x in got), sentences.most_common(1))
    print("\n=== tricks")
    for new in (False, True):
        n, with_trick, top = stats[new]
        common = f'most common: "{top[0][0]}" x{top[0][1]}' if top else "none"
        print(f"  {'new offer + list' if new else '#95 offer       '}: {with_trick}/{n} replies boss him; {common}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("log", type=Path)
    ap.add_argument("--upto", type=int, nargs="+", default=[65], help="the history as it was up to this seq")
    ap.add_argument("--keep", type=int, nargs="+", default=[SAID_KEEP], help="the list's length")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--tricks", action="store_true", help="the trick offer instead")
    a = ap.parse_args()
    load_dotenv(ROOT / ".env" if (ROOT / ".env").exists() else MAIN / ".env")
    prompt = ROOT / "prompt.txt" if (ROOT / "prompt.txt").exists() else MAIN / "prompt.txt"
    system = prompt.read_text(encoding="utf-8").strip()
    client = model_client(os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                          os.getenv("API_KEY") or "lm-studio")
    model = os.getenv("MODEL", "")
    lines = load(a.log)
    if a.tricks:
        tricks(client, model, system, lines, a.runs)
        return
    arms = [("before the fix", 0)] + [(f"list of {k}", k) for k in a.keep]
    totals = {(u, name): [0, 0, 0, 0] for u in a.upto for name, _ in arms}  # lines, same, near, to him
    for upto in a.upto:
        for run in range(a.runs):
            for name, k in arms:
                t0 = time.monotonic()
                got = session(client, model, system, lines, upto, listed=k > 0, keep=k or SAID_KEEP)
                print(f"\n=== from seq {upto}, run {run + 1}, {name}: {len(got)} lines, "
                      f"{time.monotonic() - t0:.0f} s")
                for line, rep in got:
                    print(f"  {rep or '':5}{line}")
                t = totals[(upto, name)]
                t[0] += len(got)
                t[1] += sum(rep == "SAME" for _, rep in got)
                t[2] += sum(rep == "NEAR" for _, rep in got)
                t[3] += sum(bool(_TO_HIM.search(line)) for line, _ in got)
    print(f"\n=== totals over {a.runs} run(s) each")
    for (upto, name), (n, same, near, to_him) in totals.items():
        print(f"  from seq {upto}, {name:15}: {n} lines, {same} word for word, {near} nearly "
              f"({(same + near) / max(n, 1):.0%} repeats); {to_him / max(n, 1):.0%} said to him")


if __name__ == "__main__":
    main()
