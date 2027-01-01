"""The prompt in two parts: what's the same at every launch, and what isn't.

The Mac reuses what it has read of a prompt only up to the first difference, and the model's
template puts the tools after the system message. With memory, version and projects in the system
message, any change to them made it read the whole prompt again (about 20 s before his first word).
So the system message holds only `fixed`, and `facts` go in a message of their own after the tools
(agent.py request_messages). APPY_FACTS_LAST=0 puts it all in the system message as before.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

from memory_client import MEMORY_RULES, memory_text, system_prompt


@dataclass(frozen=True)
class Prompt:
    fixed: str
    facts: str = ""

    def fingerprint(self) -> tuple[str, str]:
        """Which of the two changed since the last launch (in the launch log line)."""
        fixed, facts = (hashlib.sha256(p.encode()).hexdigest()[:8] for p in (self.fixed, self.facts))
        return fixed, facts


def facts_last(env=os.environ) -> bool:
    return env.get("APPY_FACTS_LAST", "1").strip() != "0"


def _join(*parts: str) -> str:
    return "\n\n".join(p for p in parts if p)


def build(base: str, *, memory_on: bool, context: dict | None, version_line: str = "", self_block: str = "",
          projects: str = "", extra: str = "", last_time: str = "",
          changing: str = "", last: bool = True) -> Prompt:
    """`extra` belongs to the fixed part, `changing` (why the workstation is away) to the facts.
    `context` None: the Mac is away, or memory is off. The fixed part is the same either way."""
    if not last:
        return Prompt(_join(system_prompt(base, context), version_line, self_block, extra, projects, last_time,
                            changing))
    # What he is comes after his memory, as it always did, though it hardly ever changes: before it,
    # an old note ("a lite version is being prepared") won over it (measured 28 Dec 2026)
    return Prompt(_join(base, extra, MEMORY_RULES if memory_on else ""),
                  _join(memory_text(context) if context is not None else "", version_line, self_block,
                        projects, last_time, changing))


def tool_order(steady: list[dict], varying: list[dict]) -> list[dict]:
    """The tools that depend on what's running at start (cameras, robots) go last: without them
    everything before is still the same."""
    return [*steady, *varying]
