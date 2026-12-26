"""The values the scenarios are built on, stated here a second time on purpose: if the hub's change, the tests notice.

The two pure functions are tested in Rust, in hub/crates/rules. For the tables in test_automation.py they are run through
the same crate by the small program `rules-table`.
"""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import asdict, dataclass, replace

SENSOR_ID, BACKUP_SENSOR_ID, FAN_ID = "sensor-livingroom-01", "sensor-livingroom-02", "fan-livingroom-01"
COOL_TEMPERATURE_C = 27.0


@dataclass
class Timing:
    dwell_s: float = 300.0
    min_hold_s: float = 300.0
    arrival_grace_s: float = 120.0
    away_after_s: float = 600.0
    unattended_s: float = 1800.0
    stale_after_s: float = 60.0


REAL_TIMING = Timing()


class InForce(Timing):
    """Equal to the real timing only if the hub says that the real timing is what it is using now."""

    def __eq__(self, other: object) -> bool:
        from ..process import hub

        return hub.do("live")["realTimeInForce"] and asdict(self) == asdict(other)


timing = InForce(**asdict(replace(REAL_TIMING)))


@dataclass(frozen=True)
class FanContext:
    home: str
    override: str | None
    fan_available: bool
    fan_level: int
    has_pending_command: bool
    hold_remaining_s: float
    temperature_c: float | None
    reading_fresh: bool


def _ask(*words: object) -> list[str]:
    program = os.path.join(os.path.dirname(os.environ["HOMEPULSE_HUB"]), "examples", "rules-table")
    text = ["none" if word is None else str(word).lower() for word in words]
    return subprocess.run([program, *text], check=True, capture_output=True, text=True).stdout.split()


def desired_fan_level(ctx: FanContext) -> tuple[int | None, str]:
    temperature = ctx.temperature_c if ctx.reading_fresh else None   # in Rust: no fresh reading, no temperature
    level, reason = _ask("fan", ctx.home, ctx.override, ctx.fan_available, ctx.fan_level, ctx.has_pending_command,
                         ctx.hold_remaining_s, temperature)
    return json.loads(level.replace("none", "null")), reason


def next_home_state(state: str, seconds_in_state: float, seconds_since_presence: float | None) -> str:
    return _ask("home", state, seconds_in_state, seconds_since_presence)[0]


def fan_level_when_nobody_home(_current_level: int) -> int:
    return 0
