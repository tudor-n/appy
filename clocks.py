"""The clock for what counts in hours. time.monotonic stands still while the laptop sleeps: after a
night with the lid closed, Tudor had been away for "40 seconds" (31 Dec 2026)."""
import time


def since_boot() -> float:
    """time.monotonic with the time asleep counted (Linux only; elsewhere the same as that)."""
    if not hasattr(time, "CLOCK_BOOTTIME"):
        return time.monotonic()
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def asleep() -> float:
    """How long the laptop has slept since it started, in seconds."""
    return since_boot() - time.monotonic()
