"""Live check of the tablet's Mermaid renderer: mmdc with the system Chrome, and the model's one
fix for a diagram that doesn't parse (the whiteboard probe's "Edge IR" node).

    .venv/bin/python dev/check_mermaid.py            # rendering only
    .venv/bin/python dev/check_mermaid.py --fix      # also asks the Mac's Gemma for the fix

Needs `cd tablet/mermaid && npm ci` first. Writes the PNGs to /tmp/appy-mermaid-check/.
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from tablet.mermaid import Diagrams, MermaidError, llm_fixer, render_mermaid  # noqa: E402

GOOD = "graph TD\n  A[Tablet] --> B(Appy)\n  B --> C{Shown?}\n  C -->|yes| D[SHOWN tab]"
BAD = "graph TD\n  Camera --> Edge IR\n  Edge IR --> Board"
OUT = Path("/tmp/appy-mermaid-check")
failures = []


def check(label, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {label}{'  ' + detail if detail else ''}")
    if not ok:
        failures.append(label)


def main():
    OUT.mkdir(exist_ok=True)
    t = time.monotonic()
    png = render_mermaid(GOOD)
    (OUT / "good.png").write_bytes(png)
    check("a good diagram renders", png[:4] == b"\x89PNG", f"{time.monotonic() - t:.1f} s")
    try:
        render_mermaid(BAD)
        check("a bad diagram fails", False)
    except MermaidError as exc:
        check("a bad diagram fails with Mermaid's error", "Parse error" in str(exc), str(exc)[:80])
    if "--fix" in sys.argv:
        from agent import model_client
        from taste.llm import JsonLLM
        client = model_client(base_url=os.getenv("BASE_URL") or "http://127.0.0.1:1234/v1",
                              api_key=os.getenv("API_KEY", "ollama"))
        llm = JsonLLM(client, os.getenv("MODEL", "gemma"), max_tokens=800)
        t = time.monotonic()
        fixed = Diagrams(fix=llm_fixer(llm)).draw(BAD)
        if fixed:
            (OUT / "fixed.png").write_bytes(fixed)
        check("the model fixes it in one go", fixed is not None, f"{time.monotonic() - t:.1f} s")
    print(f"\nimages in {OUT}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
