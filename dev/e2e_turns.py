"""Drive a running Appy with typed turns over the overlay's WebSocket (what the overlay's
text box sends), and record what came back: his replies, the cards, memory chips, how
long each turn took, and what Spotify says is playing after it. For end-to-end checks of
the model's tool choices with the real prompt, without a microphone.

    .venv/bin/python dev/e2e_turns.py script.txt [out.jsonl]

script.txt: one turn per line. `# ...` is a comment, `!wait N` sleeps N seconds,
`!undo` presses Undo on the last memory chip, `!shot NAME` takes a screenshot next
to the output file, `!end` seeks to 3 s before the end of the
song playing (so the auto-DJ moves on). Appy must already be running (bin/appy).
"""
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import websockets  # noqa: E402

from spotify import Spotify  # noqa: E402
from spotify_auth import TokenStore  # noqa: E402

URL = "ws://127.0.0.1:8001/ws"
IDLE_FOR = 2.5  # the turn is over once status has been idle this long after it started
TURN_LIMIT = 90.0


def playing(sp):
    try:
        body = sp._request("GET", "/me/player") or {}
    except Exception as e:
        return {"error": type(e).__name__}
    item = body.get("item") or {}
    return {"song": f"{item.get('name')} - {', '.join(a['name'] for a in item.get('artists') or [])}"
            if item else None,
            "playing": body.get("is_playing"), "device": (body.get("device") or {}).get("name"),
            "context": (body.get("context") or {}).get("uri"), "repeat": body.get("repeat_state"),
            "shuffle": body.get("shuffle_state")}


async def turn(ws, text, chips):
    await ws.send(json.dumps({"type": "user_text", "text": text}))
    start, busy, idle_since = time.monotonic(), False, None
    out = {"said": text, "replies": [], "cards": [], "chips": [], "errors": []}
    first_reply = None
    while time.monotonic() - start < TURN_LIMIT:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
        except asyncio.TimeoutError:
            raw = None
        if raw:
            msg = json.loads(raw)
            kind = msg.get("type")
            if kind == "status":
                if msg.get("state") != "idle":
                    busy, idle_since = True, None
                elif busy and idle_since is None:
                    idle_since = time.monotonic()
            elif kind == "response" and msg.get("text"):
                out["replies"].append(msg["text"])
                first_reply = first_reply or time.monotonic() - start
            elif kind == "widget":
                out["cards"].append({k: v for k, v in msg.items() if k != "type"})
            elif kind == "memory_committed":
                out["chips"].append({k: msg.get(k) for k in ("kind", "summary", "facts", "commit")})
                chips.append(msg)
            elif kind == "memory_error":
                out["errors"].append(msg.get("text"))
        if busy and idle_since and time.monotonic() - idle_since >= IDLE_FOR:
            break
    out["seconds"] = round(time.monotonic() - start, 1)
    out["first_reply_s"] = round(first_reply, 1) if first_reply else None
    return out


async def main(script: Path, out_path: Path):
    sp = Spotify(TokenStore())
    lines = [l.rstrip() for l in script.read_text().splitlines()]
    chips: list[dict] = []
    last_chip = None
    async with websockets.connect(URL, max_size=None) as ws:
        with out_path.open("a") as out:
            for line in lines:
                if not line or line.startswith("#"):
                    if line:
                        print(line, flush=True)
                    continue
                if line.startswith("!wait"):
                    await asyncio.sleep(float(line.split()[1]))
                    continue
                if line.startswith("!shot"):
                    name = line.split()[1] if len(line.split()) > 1 else "shot"
                    png = out_path.parent / f"{name}.png"
                    subprocess.run(["spectacle", "-b", "-n", "-f", "-o", str(png)], timeout=20)
                    print(json.dumps({"said": line, "file": str(png)}), flush=True)
                    continue
                if line == "!end":
                    body = sp._request("GET", "/me/player") or {}
                    item = body.get("item") or {}
                    sp._request("PUT", "/me/player/seek",
                                params={"position_ms": max(0, item.get("duration_ms", 0) - 3000)})
                    await asyncio.sleep(8)
                    rec = {"said": "!end", "after": playing(sp)}
                elif line == "!undo":
                    # only the chip the turn before made: never "undo the newest change"
                    # blindly, which could revert something else
                    commits = [last_chip["commit"]] if last_chip and last_chip.get("commit") else None
                    if commits:
                        await ws.send(json.dumps({"type": "memory_undo", "commits": commits}))
                        await asyncio.sleep(4)
                    rec = {"said": "!undo", "commits": commits, "skipped": not commits}
                else:
                    before = len(chips)
                    rec = await turn(ws, line, chips)
                    last_chip = chips[-1] if len(chips) > before else None
                    await asyncio.sleep(2)
                    rec["after"] = playing(sp)
                print(json.dumps(rec, ensure_ascii=False), flush=True)
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                out.flush()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2] if len(sys.argv) > 2 else "e2e.jsonl")))
