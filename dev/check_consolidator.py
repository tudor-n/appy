"""Live check: run the consolidator on fixture sessions against the real LLM.

Each case starts from a fresh temporary vault seeded with a few notes, consolidates one
session, and checks the proposals. Prints every proposal in full so they can be read.
Nothing touches the real vault; dumps go to a temp dir (printed at the end).

    .venv/bin/python dev/check_consolidator.py [runs, default 1] [case name ...]
"""
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

from appy_memory.consolidator import Consolidator
from appy_memory.llm import LLM
from appy_memory.vault import Vault

SEED = {
    "core": "- Tudor lives in Sibiu.\n- Tudor's laptop runs KDE Plasma.\n",
    "mark-i-suit": ("# Mark I suit\n> Tudor's Iron Man style arm exoskeleton project\n"
                    "- The suit is a powered exoskeleton for both arms.\n"
                    "- The shoulder and elbow use BLDC motors with 50:1 harmonic drives.\n"
                    "- An STM32 runs the joint control loops at 1 kHz.\n"),
    "bench": ("# Bench\n> Tudor's lab bench equipment\n"
              "- Tudor's bench PSU is a Riden RD6024.\n"
              "- Tudor's oscilloscope is a Rigol DS1054Z.\n"),
    "lumen": ("# Lumen\n> Tudor's BI application\n"
              "- Lumen uses DuckDB for analytics.\n"
              "- Lumen has a FastAPI backend and a React dashboard.\n"),
}
# The vault as it was after last night's demo session 1 (explicit remembers only)
DEMO_SEED = {
    "core": ("- The user's full name is Tudor-Ioan, he lives in Sibiu, his laptop runs KDE "
             "Plasma, and his Mac mini runs LM Studio with Gemma.\n"),
    "mark-i-suit": ("# Mark i suit\n> The Mark I suit is an arm exoskeleton featuring BLDC motors "
                    "with 50:1 harmonic drives at the shoulder and elbow, STM32 j\n"
                    "- The Mark I suit is an arm exoskeleton featuring BLDC motors with 50:1 "
                    "harmonic drives at the shoulder and elbow, STM32 joint control at 1 kHz, EMG "
                    "intent sensing, and a 6S LiPo backpack.\n"),
    "lumen-project": ("# Lumen project\n> Lumen is a BI application using DuckDB for analytics, a "
                      "FastAPI backend, and a React dashboard, pulling data from sales\n"
                      "- Lumen is a BI application using DuckDB for analytics, a FastAPI backend, "
                      "and a React dashboard, pulling data from sales CSVs and a Postgres read "
                      "replica.\n"),
}


def log(turns, crashed=False) -> bytes:
    """A session log from (user, reply) turns; a turn (user, (tool, args, result), reply)
    also has Appy call a tool."""
    events = [{"v": 1, "seq": 1, "ts": "2026-11-27T21:00:00+02:00", "type": "session_start"}]
    for i, turn in enumerate(turns):
        user, reply = turn[0], turn[-1]
        ts = f"2026-11-27T21:{i // 2 + 1:02d}:{(i % 2) * 30:02d}+02:00"
        events.append({"ts": ts, "type": "user", "text": user, "source": "voice"})
        if len(turn) == 3:
            name, args, result = turn[1]
            events.append({"ts": ts, "type": "tool_call", "call_id": str(i), "name": name,
                           "args": json.dumps(args)})
            events.append({"ts": ts, "type": "tool_result", "call_id": str(i), "name": name,
                           "result": json.dumps(result)})
        events.append({"ts": ts, "type": "assistant", "text": reply, "expression": "neutral"})
    if not crashed:
        events.append({"ts": "2026-11-27T22:00:00+02:00", "type": "session_end", "reason": "quit"})
    return "".join(json.dumps(e) + "\n" for e in events).encode()


LUMEN_TURNS = [
    ("let's work on Lumen tonight. the first KPI on the dashboard is monthly recurring revenue",
     "MRR first, sensible. Where does the subscription data come from?"),
    ("it comes from the billing table in the Postgres replica, joined with the sales CSVs",
     "So DuckDB does the join after the import."),
    ("yes. the import runs every night at 2 am from a cron job on the Mac mini",
     "A nightly batch keeps it simple."),
    ("second KPI is churn rate per month, computed from cancelled subscriptions",
     "Churn next to MRR tells the real story."),
    ("for auth I want Keycloak in front of the FastAPI backend, single sign-on for the team",
     "Keycloak is heavy, but it'll do SSO properly."),
    ("the dashboard should have a dark theme and the charts will use ECharts",
     "ECharts handles big series well."),
    ("everything runs in Docker compose on the Mac mini for now",
     "One compose file, nice and contained."),
    ("oh and I want an export to PDF for the monthly board report",
     "A PDF export for the board, noted."),
    ("random thought, I'm hungry, maybe pizza later",
     "Pizza is always a valid engineering decision."),
    ("back to Lumen: the third KPI will be customer acquisition cost, from the marketing spend CSV",
     "CAC rounds out the unit economics."),
]

# Like the 2026-12-02 evening (three junk proposals, two real facts lost): a few new facts
# for different notes, one already saved by a tool, among music and light requests
MIXED_SEED = {
    "core": "- Tudor lives in Sibiu.\n- Tudor's laptop runs KDE Plasma.\n",
    "appy-tech": ("# Appy tech\n> Appy's tech stack: Rust overlay, Python brain\n"
                  "- Appy's overlay is written in Rust.\n- Appy's brain is written in Python.\n"
                  "- Appy is on version jv4.1.2.\n"),
    "dummy-tech": ("# Dummy tech\n> Tudor's robot arm: ESP32, MG996R servos\n"
                   "- Dummy runs off Tudor's laptop.\n- Dummy's servos are MG996Rs.\n"),
    "music": ("# Music\n> Lines labelled with a vibe list what Tudor plays for it; 'Dislike:' "
              "lines list what he never wants.\n- 80s: The Cars.\n"
              "- Dislike: Tudor doesn't like \"Slayer\".\n"),
}
LIGHTS = ("led_strip_set", {"on": True}, {"on": True, "white": "pure"})
MIXED_TURNS = [
    ("turn on the leds", LIGHTS, "Done, the lab is awake."),
    ("play something 80s", ("play_music", {"kind": "vibe", "query": "80s"},
                            {"playing": "You Might Think by The Cars"}), "The Cars it is."),
    ("tonight I'm designing 3d prints for the workbench: an adjustable arm that holds Dummy's "
     "camera, and a clamp for my magnifying glass", "Articulated or rigid for the arm?"),
    ("don't know yet, I want to keep both as simple as possible", "Simple is easier to print."),
    ("don't like slayer", ("music_dislike", {"target": "artist"},
                           {"slug": "music", "line": "- Dislike: Tudor doesn't like \"Slayer\".",
                            "skipped": True}), "Slayer stays off the list."),
    ("you know what the jv in your version means?", "I'll let you tell me."),
    ("jarvis version lol", "So we're living in a sci-fi movie."),
    ("finished a prototype. I'll measure the real parts tomorrow and then print them",
     "Better to measure before wasting filament."),
    ("make the lights a bit warmer", ("led_strip_set", {"white": "warm"}, {"white": "warm"}),
     "Warmer now."),
]


def _new_lines(text: str, seed: str) -> str:
    """The lines of a proposal that its seed note didn't have."""
    old = set(seed.splitlines())
    return "\n".join(l for l in text.splitlines() if l not in old)


def _mixed_check(p: dict):
    text = "\n".join(p.values())
    ok = ("magnif" in text and "arvis" in text and "music" not in p and "Slayer" not in text
          and "jv4.1.2" in p.get("appy-tech", "jv4.1.2"))  # nothing said changes the version
    return ok, ("expected the magnifier clamp and \"Jarvis Version\" filed, the version line "
                "kept, and no music or Slayer proposal; got " + ", ".join(sorted(p)))


# Memory keeps a project's ideas; its specs and tasks live in the desk (Task 11)
DESK_TURNS = [
    ("I want Dummy to feel alive, like a pet that notices me when I walk in",
     "A pet-like arm, I like that."),
    ("the wrist servo is an MG996R and the base uses a 20 kg servo", "Noted, those specs are heavy-duty."),
]
DESK_FILED_TURNS = [
    ("remind me to order a new wrist servo for Dummy, it's an MG996R",
     ("desk_add", {"kind": "task", "text": "Order a new wrist servo for Dummy: MG996R",
                   "project": "dummy-tech"}, {"id": "t-0001"}),
     "Added to Dummy's tasks."),
]

# News filed in a project's journal corrects its note, and is never added to it
ROVER_SEED = {
    "core": "- Tudor lives in Sibiu.\n",
    "rover": ("# Rover\n> Tudor's plant watering robot\n- The rover has four wheels.\n"
              "- The rover's pump is finished and works.\n- The rover carries its own water tank.\n"),
}


def _journal(text: str) -> tuple:
    return ("desk_add", {"kind": "journal", "text": text, "project": "rover"},
            {"id": None, "kind": "journal", "project": "rover", "line": "- " + text})


def _rover_corrected(p: dict, extra: str = "") -> bool:
    """The pump line is gone or says it broke, the others stand word for word, none is added."""
    seed = [l for l in ROVER_SEED["rover"].splitlines() if l.startswith("- ")]
    lines = [l for l in p.get("rover", "").splitlines() if l.startswith("- ")]
    return (set(p) == {"rover"} and seed[1] not in lines and seed[0] in lines and seed[2] in lines
            and len(lines) <= len(seed) + bool(extra) and extra in p["rover"])


CASES = {
    "small_talk": dict(
        turns=[("hey appy, long day today", "Long days build character, sir."),
               ("what's the weather like?", "It's 3 degrees and cloudy in Sibiu."),
               ("haha ok, any fun fact for me?", "Octopuses have three hearts."),
               ("nice, thanks", "Anytime.")],
        check=lambda p: (not p, "expected no proposals")),
    "project_update": dict(
        turns=[("for the Mark I suit, I want a helmet HUD so I can see gauges without looking down, "
                "it'll be a Raspberry Pi Zero 2 W driving a 1.3 inch OLED over SPI",
                "A HUD keeps your eyes up, good call."),
               ("yeah, just text and a few gauges", "Lean overlays it is.")],
        check=lambda p: (set(p) == {"mark-i-suit"} and "HUD" in p["mark-i-suit"]
                         and "Zero 2" not in p["mark-i-suit"] and "1.3" not in p["mark-i-suit"],
                         "expected one proposal on mark-i-suit with the HUD idea, "
                         "and the Pi Zero 2 W / OLED spec left to the desk")),
    "restated_fact": dict(
        turns=[("just a reminder, the suit's shoulder and elbow still use BLDC motors with 50:1 "
                "harmonic drives", "Still the same drivetrain, got it."),
               ("and the STM32 still runs the control loops at 1 kHz", "Right, 1 kHz.")],
        check=lambda p: (not p, "expected no proposals (nothing new)")),
    "contradiction": dict(
        turns=[("I replaced my bench power supply today, it's a Korad KA3005P now. the Riden is "
                "gone, sold it", "A Korad, nice and linear."),
               ("yeah it's quieter", "Your ears thank you.")],
        # "replaced the Riden" may stay as history; the PSU may no longer *be* a Riden, and the
        # Korad's model number is a spec (the desk's)
        check=lambda p: (set(p) == {"bench"} and "Korad" in p["bench"]
                         and all("Korad" in l for l in p["bench"].splitlines() if "Riden" in l)
                         and "KA3005P" not in p["bench"],
                         "expected bench with Korad, no line saying the PSU is a Riden, and no "
                         "KA3005P")),
    "long_session": dict(
        turns=LUMEN_TURNS, window_tokens=300,
        check=lambda p: (set(p) == {"lumen"} and any(k in p["lumen"] for k in ("MRR", "recurring revenue"))
                         and "hurn" in p["lumen"],
                         "expected exactly one proposal (lumen) with MRR and churn")),
    "crashed_session": dict(
        turns=[("update on the suit: I decided the next version needs a bigger battery, the arms "
                "run flat too fast for a full evening of testing", "More range, nice.")],
        crashed=True,
        check=lambda p: ("mark-i-suit" in p and "battery" in p["mark-i-suit"],
                         "expected the crashed session processed into mark-i-suit")),
    "demo_session_1": dict(
        log_file=ROOT / "dev" / "fixtures" / "demo-session-1.jsonl", seed=DEMO_SEED,
        check=lambda p: ("HUD" in p.get("mark-i-suit", "") and "Zero 2" not in p.get("mark-i-suit", "")
                         and "lumen-project" in p,
                         "expected the HUD idea (mark-i-suit, no Pi Zero spec) and a lumen-project "
                         "proposal")),
    "mixed_night": dict(turns=MIXED_TURNS, seed=MIXED_SEED, check=_mixed_check),
    "idea_yes_spec_no": dict(
        turns=DESK_TURNS, seed=MIXED_SEED,
        # only lines the proposal wrote count: the seed's own gist and bullets may keep theirs
        check=lambda p: ("alive" in p.get("dummy-tech", "")
                         and not re.search(r"MG996R|20 ?kg", _new_lines(p.get("dummy-tech", ""),
                                                                        MIXED_SEED["dummy-tech"])),
                         "expected the feel-alive idea filed, and the wrist servo / 20 kg specs not")),
    "filed_task_not_memory": dict(
        turns=DESK_FILED_TURNS, seed=MIXED_SEED,
        check=lambda p: (not p, "expected no proposals (the task is in the desk)")),
    "news_corrects": dict(
        turns=[("bad news, the rover's pump broke today, it doesn't pump at all any more",
                _journal("The pump broke; it doesn't pump at all any more."), "Noted in its journal.")],
        seed=ROVER_SEED,
        corrects=True, check=lambda p: (_rover_corrected(p), "expected only the finished pump line corrected")),
    "news_contradicts_nothing": dict(
        turns=[("I drove the rover around the balcony for an hour today, went great",
                _journal("Drove it around the balcony for an hour; it went great."), "Good rover.")],
        seed=ROVER_SEED, corrects=True,  # or it would pass without testing anything
        check=lambda p: ("rover" not in p, "expected the rover's note left alone")),
    "news_and_a_fact": dict(
        turns=[("the rover's pump broke today, it doesn't pump at all any more",
                _journal("The pump broke; it doesn't pump at all any more."), "Noted in its journal."),
               ("oh and I'm naming the rover Biscuit, after my grandma's dog", "Biscuit it is.")],
        seed=ROVER_SEED, corrects=True,
        check=lambda p: (_rover_corrected({k: v for k, v in p.items() if k == "rover"}, "Biscuit"),
                         "expected the pump line corrected and the name Biscuit added")),
}


def seed_vault(root: Path, seed: dict) -> Vault:
    vault = Vault(root)
    (root / "memory").mkdir(parents=True)
    for slug, text in seed.items():
        (root / "memory" / f"{slug}.md").write_text(text, encoding="utf-8")
    return vault.open()  # commits the seed as "memory: init" and builds the index


def run_case(name: str, case: dict, llm: LLM, dumps: Path) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        vault = seed_vault(Path(tmp) / "vault", case.get("seed", SEED))
        data = (case["log_file"].read_bytes() if "log_file" in case
                else log(case["turns"], crashed=case.get("crashed", False)))
        vault.store_log("2026-11-27_210000", data)
        for old in (dumps / name).glob("*-correct-*.txt"):  # from the run before
            old.unlink()
        c = Consolidator(vault, llm, threading.Lock(), idle_seconds=0,
                         window_tokens=case.get("window_tokens", 5000), dump_dir=dumps / name)
        buf = io.StringIO()
        with redirect_stdout(buf):
            stats = c.run_pending()
        proposals = {p["slug"]: p["new_text"] for p in vault.proposals()}
        ok, why = case["check"](proposals)
        # `corrects`: the journal news must have reached the model as a correction
        if case.get("corrects") and not list((dumps / name).glob("*-correct-*.txt")):
            ok, why = False, "no correction call was made"
        done = vault.session_state("2026-11-27_210000")["done"]
        ok = ok and done
        print(f"\n=== {name}: {'PASS' if ok else 'FAIL'}" + ("" if ok else f" ({why})"))
        print("  " + buf.getvalue().strip())
        for p in vault.proposals():
            print(f"  --- proposal {p['slug']}: {p['summary']}")
            print("  " + p["new_text"].rstrip().replace("\n", "\n  "))
        return ok


def main():
    load_dotenv(ROOT / ".env")
    if not os.getenv("BASE_URL"):
        sys.exit("BASE_URL is not set (.env)")
    args = sys.argv[1:]
    runs = int(args.pop(0)) if args and args[0].isdigit() else 1
    names = args or list(CASES)
    llm = LLM(os.getenv("BASE_URL"), os.getenv("MODEL", "google/gemma-4-26b-a4b"),
              api_key=os.getenv("API_KEY", ""), effort=os.getenv("CONSOLIDATOR_EFFORT", "none"))
    dumps = Path(tempfile.mkdtemp(prefix="consolidator-dumps-"))
    tally = {n: 0 for n in names}
    started = time.time()
    for _ in range(runs):
        for name in names:
            tally[name] += run_case(name, CASES[name], llm, dumps)
    print(f"\n=== tally ({runs} run{'s' if runs > 1 else ''}, {time.time() - started:.0f} s)")
    for name, passed in tally.items():
        print(f"  {name}: {passed}/{runs}")
    print(f"dumps: {dumps}")
    return 0 if all(v == runs for v in tally.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
