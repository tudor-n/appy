"""Grades and compares the arms run.py wrote. Prints counts only; the files stay in --out-dir.

    compare.py grade --out-dir RESULTS    to_grade.jsonl {key, truth, history, reply, calls}, without
                                          the arm and in no order, and key.json {key: where it's from}
    compare.py report --out-dir RESULTS   report.md, from the grader's grades.jsonl {key, ok, why}

A key goes by what was said, so grading again after more runs keeps the grades there are.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from statistics import median

BASE, FINAL = "base", "all"
ORDER = (BASE, "fix1", "fix1+3", FINAL)
GOOD = 0.8  # a row is right when 4 of its 5 runs are
OURS = {"rows.jsonl", "to_grade.jsonl", "grades.jsonl"}
OPENERS_TARGET, REPLIES_TARGET, SLOWER = 24, 15, 1.10


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def key_of(r: dict) -> str:
    said = json.dumps([r["arm"], r["id"], r["run"], r["reply"], r["calls"]], ensure_ascii=False)
    return hashlib.sha256(said.encode("utf-8")).hexdigest()[:12]


class Results:
    def __init__(self, folder: Path):
        self.folder = folder
        self.rows = {r["id"]: r for r in read(folder / "rows.jsonl")}
        latest = {}  # a failed request may have been run again: the last one counts
        for path in sorted(folder.glob("*.jsonl")):
            if path.name not in OURS:
                latest |= {(r["arm"], r["id"], r["run"]): r for r in read(path)}
        self.failed = [r for r in latest.values() if "error" in r]
        self.records = [r for r in latest.values() if "error" not in r]
        found = {r["arm"] for r in latest.values()}
        self.arms = [a for a in ORDER if a in found] + sorted(found - set(ORDER))
        grades = folder / "grades.jsonl"
        self.grades = {g["key"]: g for g in read(grades)} if grades.exists() else {}
        self.verdicts = defaultdict(list)  # (arm, id) -> [(ok, record)]
        self.ungraded = 0
        for r in self.records:
            if r["part"] == "cost":
                continue
            ok = self.verdict(r)
            if ok is None:
                self.ungraded += 1
            else:
                self.verdicts[r["arm"], r["id"]].append((ok, r))

    def to_grade(self) -> list[dict]:
        return [r for r in self.records if r["part"] != "cost" and r["picked"] is not False]

    def verdict(self, r: dict) -> bool | None:
        if r["picked"] is False:  # what a mistake should come to, and a loss for a topic really open
            return self.rows[r["id"]]["label"] != "ok"
        grade = self.grades.get(key_of(r))
        return None if grade is None else bool(grade["ok"])

    def share(self, arm: str, ids) -> float | None:
        oks = [ok for id in ids for ok, _ in self.verdicts.get((arm, id), ())]
        return sum(oks) / len(oks) if oks else None

    def right(self, arm: str, id: str) -> bool | None:
        share = self.share(arm, [id])
        return None if share is None else share >= GOOD

    def count(self, arm: str, id: str) -> str:
        found = self.verdicts.get((arm, id), ())
        return f"{arm} {sum(ok for ok, _ in found)}/{len(found)}"

    def ids(self, part: str, group: str | None = None) -> list[str]:
        return [i for i, r in self.rows.items() if r["part"] == part and group in (None, r.get("group"))]


def grade(res: Results) -> None:
    keys, out = {}, []
    for r in res.to_grade():
        row, key = res.rows[r["id"]], key_of(r)
        keys[key] = {k: r[k] for k in ("arm", "part", "id", "run")}
        history = [{"role": m["role"], "text": m["text"]} for m in row["history"]]
        out.append({"key": key, "truth": row["truth"],
                    "history": history + [{"role": "user", "text": row["prompt"]}],
                    "reply": r["reply"], "calls": r["calls"]})
    out.sort(key=lambda g: g["key"])  # hashes: as good as shuffled
    (res.folder / "to_grade.jsonl").write_text(
        "".join(json.dumps(g, ensure_ascii=False) + "\n" for g in out), encoding="utf-8")
    (res.folder / "key.json").write_text(json.dumps(keys, indent=1), encoding="utf-8")
    print(f"{len(out)} replies to grade, {sum(k in res.grades for k in keys)} have a grade")


def percent(share: float | None) -> str:
    return "-" if share is None else f"{share:.0%}"


def first_token(res: Results, arm: str, parts) -> float | None:
    times = [r["first_token_s"] for r in res.records
             if r["arm"] == arm and r["part"] in parts and r["first_token_s"] is not None]
    return median(times) if times else None


def table(res: Results) -> list[str]:
    groups = list(dict.fromkeys(r["group"] for r in res.rows.values() if r.get("group")))
    kinds = [("openers", None), ("replies", None), ("ok", None), ("new", None)] + [("new", g) for g in groups]
    out = ["Rows right in at least 4 of 5 runs, and the share of right runs.", "",
           "| part | " + " | ".join(res.arms) + " |", "|---" * (len(res.arms) + 1) + "|"]
    for part, group in kinds:
        ids, cells = res.ids(part, group), []
        for arm in res.arms:
            judged = [v for i in ids if (v := res.right(arm, i)) is not None]
            cells.append(f"{sum(judged)}/{len(judged)} ({percent(res.share(arm, ids))})" if judged else "-")
        out.append(f"| {part}{f': {group}' if group else ''} | " + " | ".join(cells) + " |")
    for part in ("openers", "ok"):
        cells = []
        for arm in res.arms:
            picked = {r["id"]: r["picked"] for r in res.records
                      if r["arm"] == arm and r["part"] == part and r["picked"] is not None}
            cells.append(f"{sum(picked.values())}/{len(picked)}" if picked else "-")
        out.append(f"| {part}: topic could be picked | " + " | ".join(cells) + " |")
    return out


def targets(res: Results, lost: list[str]) -> list[str]:
    def rights(part):
        return sum(bool(res.right(FINAL, i)) for i in res.ids(part)), len(res.ids(part))

    def line(ok, text):
        return f"- {'met' if ok else 'not measured' if ok is None else 'MISSED'}: {text}"

    def versus(group, better):
        was, now = (res.share(a, res.ids("new", group)) for a in (BASE, FINAL))
        ok = None if was is None or now is None else now > was if better else now >= was
        return line(ok, f"new questions{f', {group}' if group else ''}: {percent(was)} -> {percent(now)} "
                        f"({'better' if better else 'no worse'})")

    openers, replies = rights("openers"), rights("replies")
    was, now = (first_token(res, a, ("replies", "new")) for a in (BASE, FINAL))
    return [line(openers[0] >= OPENERS_TARGET, f"openers not picked or right: {openers[0]} of {openers[1]}"
                                               f" (at least {OPENERS_TARGET})"),
            line(replies[0] >= REPLIES_TARGET, f"replies right in 4 of 5: {replies[0]} of {replies[1]}"
                                               f" (at least {REPLIES_TARGET})"),
            line(not lost, f"correct rows lost: {len(lost)} (none)"),
            versus(None, True), versus("open", False), versus("small_talk", False),
            line(None if not was or not now else now <= was * SLOWER,
                 f"first token, median of replies and new questions: {was} s -> {now} s (at most 10% slower)")]


def changed(res: Results) -> list[str]:
    """Each row whose verdict changed, one run of each side that shows it."""
    out = []
    for id, row in res.rows.items():
        was, now = res.right(BASE, id), res.right(FINAL, id)
        if None in (was, now) or was == now:
            continue
        out += [f"### {id} ({'wrong -> right' if now else 'right -> WRONG'})", "",
                f"- asked: {' '.join(row['prompt'].split())}", f"- truth: {' '.join(row['truth'].split())}"]
        for arm, right in ((BASE, was), (FINAL, now)):
            r = next(r for ok, r in res.verdicts[arm, id] if ok == right)
            calls = ", ".join(f"{c['name']}({c['args']})" for c in r["calls"])
            said = "topic not picked" if r["picked"] is False else (r["reply"] or "") + (f" [{calls}]" if calls else "")
            why = res.grades.get(key_of(r), {}).get("why")
            out.append(f"- **{res.count(arm, id)}**: {said}" + (f" ({why})" if why else ""))
        out.append("")
    return out or ["None."]


def report(res: Results) -> None:
    mistakes = [i for i in res.ids("openers") + res.ids("replies") if res.right(BASE, i) is not None]
    never = [i for i in mistakes if res.share(BASE, [i]) == 1]
    out = ["# With and without", "", f"{len(res.failed)} failed request(s), {res.ungraded} ungraded: left out.",
           "", "## By part", "", *table(res)]

    def section(title, ids, *arms):
        out.extend(["", f"## {title}", "", f"{len(ids)}.", ""])
        out.extend(f"- {i}: {', '.join(res.count(a, i) for a in arms)}" for i in ids)

    compared = FINAL in res.arms and BASE in res.arms
    last = FINAL if FINAL in res.arms else res.arms[-1] if res.arms else BASE
    lost = [i for i in res.ids("ok") if res.right(last, i) is False]
    if compared:
        out += ["", "## Targets", "", *targets(res, lost)]
    section("Not repeated by today's code", never, *res.arms)
    section("Repeated by today's code", [i for i in mistakes if i not in never], *res.arms)
    if compared:
        rest = [i for i in mistakes if i not in never and res.right(FINAL, i) is not None]
        fixed = [i for i in rest if not res.right(BASE, i) and res.right(FINAL, i)]
        section("Fixed", fixed, *res.arms)
        section("Still wrong", [i for i in rest if not res.right(FINAL, i)], *res.arms)
        section("Mostly right before and after", [i for i in rest if res.right(BASE, i) and res.right(FINAL, i)],
                *res.arms)
    section("Lost", lost, *res.arms)
    out += ["", "## Cost", "", "| | " + " | ".join(res.arms) + " |", "|---" * (len(res.arms) + 1) + "|"]
    fixed_part = {a: [r["prompt_tokens"] for r in res.records if r["arm"] == a and r["id"] == "cost/warm"]
                  for a in res.arms}
    out.append("| system prompt and tools, tokens | " + " | ".join(
        str(median(t)) if (t := [n for n in fixed_part[a] if n]) else "-" for a in res.arms) + " |")
    for label, pick in (("first token, prompt read afresh", "cost/cold"), ("first token, prompt cached", "cost/warm")):
        times = {a: [r["first_token_s"] for r in res.records if r["arm"] == a and r["id"] == pick
                     and r["first_token_s"] is not None] for a in res.arms}
        out.append(f"| {label}, s | " + " | ".join(str(median(times[a])) if times[a] else "-" for a in res.arms) + " |")
    for part in ("openers", "replies", "ok", "new"):
        out.append(f"| first token, {part}, s | " + " | ".join(
            str(first_token(res, a, (part,)) or "-") for a in res.arms) + " |")
    if compared:
        out += ["", "## Replies whose verdict changed", "", *changed(res)]
    (res.folder / "report.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"report.md: {len(mistakes)} mistakes graded on {BASE}, {len(mistakes) - len(never)} repeat, "
          f"{len(lost)} correct rows lost on {last}, {res.ungraded} ungraded, {len(res.failed)} failed")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("what", choices=("grade", "report"))
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    {"grade": grade, "report": report}[args.what](Results(args.out_dir))


if __name__ == "__main__":
    main()
