"""Appy's desk, memory and version as they were at a moment, from their git history.

The desk and memory are served by the memory service's own code behind a TestClient: nothing here
reaches the Mac. The service and the clients are imported when needed, so they're those of the
checkout run.py put on sys.path."""
from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path


@dataclass
class State:
    desk_client: object      # desk_client.DeskClient
    context: dict            # memory's {"core", "index"}, as the system prompt gets it
    version: str             # "jv4.7.23", "" from before he had one
    releases: str            # WHATS_NEW.md
    today: date
    at: datetime
    memory_client: object    # memory_client.MemoryClient
    app: object              # the service, for the idle pass (app.state.threads)
    desk: object             # appy_memory.desk.Desk
    desk_commit: str


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def commit_at(repo: Path, ts: str, rev: str = "HEAD") -> str:
    """The last first-parent commit of `rev` at or before `ts` (ISO, with its offset)."""
    whole = datetime.fromisoformat(ts).replace(microsecond=0).isoformat()  # git misreads fractions
    sha = _git(repo, "rev-list", "-1", "--first-parent", f"--before={whole}", rev).strip()
    if not sha:
        raise ValueError(f"{repo.name} has no commit before {whole}")
    return sha


def _copy(repo: Path, sha: str, out: Path) -> Path:
    """A clone of `repo` at `sha` under `out`, made once. Its files get the time of the commit that
    last changed them: memory's index orders and dates the notes by it."""
    dest = out / f"{repo.name}-{sha[:12]}"
    if dest.exists():
        return dest
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        made = Path(tmp) / "copy"
        _git(out, "clone", "-q", "--no-checkout", str(repo.resolve()), str(made))
        _git(made, "checkout", "-q", "-B", "main", sha)
        for name in _git(made, "ls-files", "-z", "*.md").split("\0"):
            if name:
                changed = int(_git(made, "log", "-1", "--format=%ct", "--", name))
                os.utime(made / name, (changed, changed))
        try:
            made.rename(dest)
        except OSError:
            if not dest.exists():  # another arm's run may have made it meanwhile
                raise
    return dest


def _release(appy: Path, ts: str) -> tuple[str, str]:
    """(VERSION, WHATS_NEW.md) of Appy's main at `ts`, "" for one that wasn't there yet."""
    main = subprocess.run(["git", "rev-parse", "-q", "--verify", "origin/main"], cwd=appy,
                          capture_output=True).returncode == 0
    try:
        sha = commit_at(appy, ts, "origin/main" if main else "HEAD")
    except ValueError:
        return "", ""
    there = _git(appy, "ls-tree", "--name-only", sha).split("\n")
    version, releases = (_git(appy, "show", f"{sha}:{name}") if name in there else ""
                         for name in ("VERSION", "WHATS_NEW.md"))
    return version.strip(), releases


def rebuild(row: dict, desk: Path, memory: Path, appy: Path, out: Path) -> State:
    """What there was at `row["ts"]`. `desk` and `memory` are clones and `appy` his repo, only read;
    the copies go under `out`."""
    from fastapi.testclient import TestClient

    from appy_memory.desk import Desk
    from appy_memory.server import create_app
    from appy_memory.vault import Vault
    from desk_client import DeskClient
    from memory_client import MemoryClient

    ts = row["ts"]
    desk_commit = commit_at(desk, ts)
    its_desk = Desk(_copy(desk, desk_commit, out / "desk")).open()
    vault = Vault(_copy(memory, commit_at(memory, ts), out / "memory")).open()
    app = create_app(vault, "t", desk=its_desk)
    http = TestClient(app, headers={"Authorization": "Bearer t"})
    memory_client = MemoryClient(http, "stale-status")
    context = memory_client.context()
    if context is None:
        raise RuntimeError("the rebuilt memory can't be read")
    version, releases = _release(appy, ts)
    at = datetime.fromisoformat(ts)
    return State(DeskClient(http, "stale-status"), context, version, releases, at.date(), at,
                 memory_client, app, its_desk, desk_commit)
