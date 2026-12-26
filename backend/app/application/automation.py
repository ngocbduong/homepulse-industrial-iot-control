"""Runs the automation rules against the stored state.

The rules themselves are pure and live in domain/rules.py. This module is the part with side effects: it reads
what the devices last reported, advances the home state, records what happened, and queues a command.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

from ..domain import clock, rules
from ..domain.models import CommandRecord, Event
from ..domain.rules import BACKUP_SENSOR_ID, FAN_ID, SENSOR_ID, FanContext, RoomReading, timing
from .ports import Storage

HOLD_EPOCH: datetime | None = None   # commands created before this moment do not start a hold (set by the demo)
SIMULATED_SENSOR: str | None = None   # sensor a demo scenario is playing; reports from the real one are set aside
_RUN_LOCK = threading.Lock()         # device reports, the timer and the demo may all call run() at once

_HOME_MESSAGES = {
    ("away", "arriving"): "Someone arrived. Automation waits to see whether they stay.",
    ("arriving", "home"): "Someone is staying. Temperature automation is active.",
    ("arriving", "away"): "They left again. Nothing was switched on.",
    ("home", "away"): "Everyone left. Manual choices were cleared and automation is in charge again.",
}
_COMMAND_MESSAGES = {
    "hot": "Room is hot: fan raised to speed 2",
    "cooled_down": "Room has cooled down: fan reduced to speed 1",
    "nobody_home": "Nobody home: fan adjusted to save energy",
}
_SOURCE_MESSAGES = {
    SENSOR_ID: ("info", "Main sensor is measuring again"),
    BACKUP_SENSOR_ID: ("warning", "Main sensor gives no temperature: using the backup sensor"),
    FAN_ID: ("warning", "No room sensor gives a temperature: using the fan's own. "
                        "If presence is unknown too, the home state is frozen"),
    None: ("critical", "No temperature source at all: automation leaves every device as it is"),
}


def _seconds(later: datetime, earlier: datetime | None) -> float | None:
    return None if earlier is None else (later - earlier).total_seconds()


def reset_home(store: Storage) -> None:
    store.clear_overrides()
    store.set_home("away", None, None, changed=True)


# ---- where the room reading comes from --------------------------------------------------------------------
def _is_fresh(device, now: datetime) -> bool:
    age = _seconds(now, device.last_seen) if device is not None else None
    return device is not None and device.online and age is not None and age <= timing.stale_after_s


def read_room(store: Storage, now: datetime) -> RoomReading:
    """Temperature: main sensor, else the backup sensor, else what the fan measures itself.

    A sensor can be online and still have no temperature (null: its measuring part failed), so each step asks for a
    value, not just for a sign of life. Presence comes from the first room sensor that reports at all. Without one it
    is None: "we cannot tell whether someone is home" is a different fact from "nobody is home", and the caller must
    not treat it as an empty house.
    """
    sensors = [device for device in map(store.get_device, (SENSOR_ID, BACKUP_SENSOR_ID)) if _is_fresh(device, now)]
    present = sensors[0].state.level > 0 if sensors else None
    fan = store.get_device(FAN_ID)
    for device in sensors + ([fan] if _is_fresh(fan, now) else []):
        if device.state.temperature_c is not None:
            return RoomReading(device.state.temperature_c, present, device.id)
    return RoomReading(None, present, sensors[0].id if sensors else None)


def _note_source(store: Storage, source: str | None) -> None:
    previous = store.sensing_source
    if previous is None and source != SENSOR_ID:
        return   # the hub has only just started and the main sensor has not reported in yet: no baseline to compare with
    store.sensing_source = source
    if previous == source or previous is None:
        return
    severity, message = _SOURCE_MESSAGES[source]
    store.add_event(Event(type="sensing_source_changed", severity=severity, device_id=source or SENSOR_ID,
                          message=message, details={"from": previous, "to": source}))


# ---- the two things automation does -----------------------------------------------------------------------
def _advance_home(store: Storage, present: bool, now: datetime) -> str:
    state, since, last_presence = store.get_home()
    if present:
        last_presence = now
    new_state = rules.next_home_state(state, _seconds(now, since) or 0.0, _seconds(now, last_presence))
    if new_state != state:
        since = now
        if new_state == "away":
            store.clear_overrides()
        store.add_event(Event(type="home_state_changed", message=_HOME_MESSAGES[(state, new_state)],
                              details={"from": state, "to": new_state}))
    store.set_home(new_state, since, last_presence, changed=new_state != state)
    return new_state


def _end_unattended_run(store: Storage, now: datetime) -> None:
    """The fan was switched on by hand while nobody was home, and nobody came: automation takes it back."""
    if store.get_override(FAN_ID) != "engaged":
        return
    last_sign_of_a_person = max(filter(None, (store.last_user_command_time(FAN_ID), store.get_home()[2])), default=None)
    seconds_unattended = _seconds(now, last_sign_of_a_person)
    if seconds_unattended is not None and seconds_unattended >= timing.unattended_s:
        store.clear_override(FAN_ID)
        store.add_event(Event(type="automation_override", device_id=FAN_ID,
                              message="Switched on by hand, but nobody came home: automation is in charge again",
                              details={"mode": None, "secondsUnattended": round(seconds_unattended)}))


def run(store: Storage) -> list[CommandRecord]:
    """Advance the home state and apply the fan rule. Called on every device report and on a timer."""
    with _RUN_LOCK:
        return _run(store)


def _run(store: Storage) -> list[CommandRecord]:
    sensor, fan = store.get_device(SENSOR_ID), store.get_device(FAN_ID)
    if sensor is None or fan is None:
        return []
    now = clock.now()
    reading = read_room(store, now)
    _note_source(store, reading.source)
    if reading.present is None:
        home = store.get_home()[0]      # cannot tell who is home: keep what we believed, change nothing
    else:
        home = _advance_home(store, present=reading.present, now=now)
        if home == "away":
            _end_unattended_run(store, now)

    last_command = store.last_command_time(fan.id)
    if HOLD_EPOCH is not None and last_command is not None and last_command < HOLD_EPOCH:
        last_command = None
    since_last_command = _seconds(now, last_command)
    context = FanContext(
        home=home,
        override=store.get_override(fan.id),
        fan_available=fan.online and fan.state.mode != "fault_lockout",
        fan_level=fan.state.level if fan.state.on else 0,
        has_pending_command=bool(store.list_pending_commands(fan.id, limit=1)),
        hold_remaining_s=0.0 if since_last_command is None else max(0.0, timing.min_hold_s - since_last_command),
        temperature_c=reading.temperature_c,
        reading_fresh=reading.temperature_c is not None,
    )
    target, reason = rules.desired_fan_level(context)
    if target is None:
        if reason == "stale_reading" and not store.has_event_since(
                "automation_paused", sensor.id, (now - timedelta(minutes=10)).isoformat()):
            store.add_event(Event(type="automation_paused", severity="warning", device_id=sensor.id,
                                  message="Temperature automation paused: no recent reading from the sensor",
                                  details={"readingAgeSeconds": _seconds(now, sensor.last_seen)}))
        return []

    command = CommandRecord(device_id=fan.id, command="setLevel", level=target, actor="automation", reason=reason)
    store.add_command(command)
    store.add_event(Event(type="automation_triggered", device_id=fan.id, message=_COMMAND_MESSAGES[reason],
                          details={"commandId": command.id, "reason": reason, "level": target, "home": home,
                                   "temperatureC": context.temperature_c, "previousLevel": context.fan_level}))
    return [command]


def record_user_command(store: Storage, command: CommandRecord) -> None:
    """A device confirmed something the user asked for by hand: remember what that says about their wishes."""
    if command.actor != "user" or command.device_id != FAN_ID:
        return
    mode = rules.override_for(command.command, command.level)
    if store.get_override(command.device_id) == mode:
        return
    store.set_override(command.device_id, mode, command.requested_by)
    store.add_event(Event(
        type="automation_override", device_id=command.device_id,
        message=("Automation paused for this device until everyone leaves: it was switched off by hand"
                 if mode == "suspended" else "Switched on by hand: automation will now adjust it by temperature"),
        details={"mode": mode, "by": command.requested_by}))
