from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..process import hub

_offset = timedelta(0)


def now() -> datetime:
    return datetime.now(tz=timezone.utc) + _offset


def advance(seconds: float) -> None:
    global _offset
    _offset += timedelta(seconds=seconds)
    hub.do("advance", seconds=seconds)


def reset() -> None:   # the hub that is started next has a clock of its own
    global _offset
    _offset = timedelta(0)
