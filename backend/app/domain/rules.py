"""The automation rules, as pure functions.

Nothing here reads a clock, a database or the network: every input is an argument. That makes each rule one
line in a test table, and lets the same rules run under compressed time in the demo.

Two small state machines and one decision:

1. Home state     away -> arriving -> home -> away
   "arriving" is the dwell: someone was sensed, but we wait to see whether they stay.
2. Manual override, per device
   suspended : the user switched it off by hand. Automation leaves it alone until everyone has left.
   engaged   : the user switched it on by hand. Automation may adjust it by temperature straight away. In an empty
               home this lasts Timing.unattended_s, so a fan switched on remotely does not run for ever.
3. desired_fan_level(): from "what we know now" to "the level the fan should have, or leave it".
"""
from __future__ import annotations

import os
from dataclasses import dataclass, fields, replace
from typing import Literal

SENSOR_ID = "sensor-livingroom-01"
BACKUP_SENSOR_ID = "sensor-livingroom-02"
FAN_ID = "fan-livingroom-01"

HOT_TEMPERATURE_C = 29.0    # at or above: fan at least level 2
COOL_TEMPERATURE_C = 27.0   # at or below: fan reduced to level 1. Between the two nothing changes (hysteresis).

HomeState = Literal["away", "arriving", "home"]


@dataclass
class Timing:
    dwell_s: float           # continuous presence before "arriving" becomes "home"
    min_hold_s: float        # quiet time after ANY command to the fan, manual or automatic
    arrival_grace_s: float   # while arriving: this long without motion means "came in and left again"
    away_after_s: float      # while home: this long without motion means "everyone left"
    unattended_s: float      # switched on by hand in an empty home: this long without anyone and automation takes over
    stale_after_s: float     # a reading older than this is not acted on (never scaled)


REAL_TIMING = Timing(dwell_s=float(os.getenv("HOMEPULSE_DWELL_S", "300")),
                     min_hold_s=float(os.getenv("HOMEPULSE_HOLD_S", "300")),
                     arrival_grace_s=120.0, away_after_s=600.0, unattended_s=1800.0, stale_after_s=60.0)
# The durations in force right now. The demo divides them to compress time; the rules themselves do not change.
timing = replace(REAL_TIMING)


def set_time_scale(scale: float) -> None:
    for field in fields(Timing):
        if field.name != "stale_after_s":
            setattr(timing, field.name, getattr(REAL_TIMING, field.name) / scale)


def next_home_state(state: HomeState, seconds_in_state: float, seconds_since_presence: float | None) -> HomeState:
    """`seconds_since_presence` is 0 when someone is sensed right now, None if nobody was ever sensed."""
    silent = float("inf") if seconds_since_presence is None else seconds_since_presence
    if state == "away":
        return "arriving" if silent == 0 else "away"
    if state == "arriving":
        if silent > timing.arrival_grace_s:
            return "away"
        return "home" if seconds_in_state >= timing.dwell_s else "arriving"
    return "away" if silent > timing.away_after_s else "home"


def fan_level_when_nobody_home(current_level: int) -> int:
    """What the fan should do once the home is empty and the user has not asked for anything.

    Decision: off. A fan cools people by moving air over skin; it does not lower the room's temperature, so in an
    empty room even the lowest speed is spent for nothing. (An air conditioner would be different: there a
    setback temperature, not "off", is the usual choice. Revisit this when an AC device kind exists.)
    """
    del current_level
    return 0


@dataclass(frozen=True)
class RoomReading:
    temperature_c: float | None
    present: bool | None        # None = nobody can tell: no working presence sensor
    source: str | None          # device the reading came from


@dataclass(frozen=True)
class FanContext:
    home: HomeState
    override: str | None            # "suspended", "engaged" or None
    fan_available: bool             # online and not in fault lockout
    fan_level: int                  # 0 when off
    has_pending_command: bool
    hold_remaining_s: float         # > 0 while a recent command must be left to stand
    temperature_c: float | None
    reading_fresh: bool


def desired_fan_level(ctx: FanContext) -> tuple[int | None, str]:
    """Returns (level to request, reason) or (None, why nothing is done). Order matters: safety and the user first."""
    if not ctx.fan_available:
        return None, "fan_unavailable"          # offline or locked out: asking again cannot help
    if ctx.has_pending_command:
        return None, "command_pending"
    if ctx.override == "suspended":
        return None, "manual_off_respected"
    if ctx.hold_remaining_s > 0:
        return None, "hold"                     # also stops automation from undoing what the user just did
    engaged = ctx.override == "engaged"
    if ctx.home == "away" and not engaged:
        target = fan_level_when_nobody_home(ctx.fan_level)
        return (target, "nobody_home") if target != ctx.fan_level else (None, "idle")
    if ctx.home == "arriving" and not engaged:
        return None, "waiting_for_dwell"
    if not ctx.reading_fresh or ctx.temperature_c is None:
        return None, "stale_reading"
    if ctx.temperature_c >= HOT_TEMPERATURE_C:
        return (2, "hot") if ctx.fan_level < 2 else (None, "idle")
    if ctx.temperature_c <= COOL_TEMPERATURE_C:
        return (1, "cooled_down") if ctx.fan_level > 1 else (None, "idle")
    return None, "comfort_band"


def override_for(command_name: str, level: int | None) -> Literal["suspended", "engaged"]:
    """What a confirmed manual command says about the user's wishes."""
    switched_off = command_name == "off" or (command_name == "setLevel" and level == 0)
    return "suspended" if switched_off else "engaged"


def describe() -> list[dict]:
    """Human-readable rules, generated from the real durations so the UI cannot drift from the behaviour."""
    minutes = lambda seconds: f"{seconds / 60:g} min"  # noqa: E731
    return [
        {"id": "HOME", "trigger": f"Motion sensed, then still present after {minutes(REAL_TIMING.dwell_s)}",
         "action": "Home is occupied: temperature automation starts"},
        {"id": "AUTO-01", "trigger": f"Occupied and {HOT_TEMPERATURE_C:g} °C or warmer", "action": "Fan to at least speed 2"},
        {"id": "AUTO-02", "trigger": f"{COOL_TEMPERATURE_C:g} °C or cooler", "action": "Fan reduced to speed 1 (not switched off)"},
        {"id": "AUTO-04", "trigger": "You switch the fan off by hand",
         "action": "Automation leaves it alone until everyone has left"},
        {"id": "AUTO-05", "trigger": f"No motion for {minutes(REAL_TIMING.away_after_s)}",
         "action": "Home is empty: fan off, manual choices cleared"},
        {"id": "AUTO-06",
         "trigger": f"You switch the fan on while nobody is home, and nobody comes for {minutes(REAL_TIMING.unattended_s)}",
         "action": "Automation takes over: fan off"},
        {"id": "HOLD", "trigger": "Any command to the fan",
         "action": f"No automatic change for {minutes(REAL_TIMING.min_hold_s)}"},
    ]
