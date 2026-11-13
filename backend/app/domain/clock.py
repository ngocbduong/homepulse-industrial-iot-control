"""The one place the hub asks "what time is it?".

Automation is full of durations (dwell, hold, grace). Routing every read of the clock through here lets tests
move time forward instantly instead of sleeping for five minutes.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

_offset = timedelta(0)


def now() -> datetime:
    return datetime.now(tz=timezone.utc) + _offset


def advance(seconds: float) -> None:
    """Test helper: pretend this much time has passed."""
    global _offset
    _offset += timedelta(seconds=seconds)


def reset() -> None:
    global _offset
    _offset = timedelta(0)
