"""Click-to-run demo scenarios.

What is simulated and what is real:
- Simulated: the room. While a scenario runs, the hub replaces the sensor's readings with a small thermal
  model (the room warms up on its own and cools according to the fan's speed) and a scripted person.
- Real: everything else. automation.run() makes the decisions, commands travel to the fan runtime the usual
  way, and the model reads the speed the fan actually reports.
- Time is compressed: automation durations are divided by TIME_SCALE (5 min of dwell = 10 s on screen).
  The clock itself is untouched, so audit timestamps stay true.
"""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..domain import clock, rules
from ..domain.models import CommandRecord, DeviceState, Event
from . import automation
from .ports import SimulatorLink, Storage

TIME_SCALE = 30.0
TICK_S = 1.0
START_TEMPERATURE_C = 29.6
# Temperature the room drifts towards for each fan speed, and how fast (fraction of the gap closed per tick).
EQUILIBRIUM_C = {0: 31.0, 1: 28.0, 2: 25.5, 3: 24.5}
DRIFT_PER_TICK = 0.10


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    summary: str
    duration_s: float
    presence: tuple[tuple[float, float], ...]          # intervals (from, to) in seconds during which someone is in the room
    notes: tuple[tuple[float, str], ...]               # what is being done TO the system; its reactions come from the audit trail
    user_off_at_s: float | None = None


SCENARIOS: dict[str, Scenario] = {s.id: s for s in (
    Scenario("stay", "Comes home and stays",
             "Someone walks in and stays. After the 5-minute dwell the fan starts, then slows down once the room has cooled.",
             42, ((3, 42),),
             ((0, "The room is warm and empty."), (3, "Someone walks in."),
              (13, "They are still here after 5 minutes."), (24, "The room is cooling down."))),
    Scenario("leave_again", "Comes in, leaves after 2 minutes",
             "Someone walks in and leaves again 2 minutes later. Nothing should be switched on.",
             20, ((3, 7),),
             ((0, "The room is warm and empty."), (3, "Someone walks in."), (7, "They leave again after 2 minutes."),
              (12, "Nobody came back."))),
    Scenario("manual_off", "Switches the fan off by hand",
             "The fan starts automatically, the person switches it off, and automation must leave it alone until they have left.",
             76, ((3, 34), (57, 76)),
             ((0, "The room is warm and empty."), (3, "Someone walks in and stays."), (22, "They switch the fan off by hand."),
              (24, "The room warms up again. The fan must stay off."), (34, "They leave home."),
              (57, "They come back and stay."), (67, "A new visit: automation is in charge again.")),
             user_off_at_s=22),
    Scenario("everyone_leaves", "Everyone leaves",
             "The fan is running for someone at home. They leave, and the empty home should stop spending power.",
             54, ((3, 24),),
             ((0, "The room is warm and empty."), (3, "Someone walks in and stays."), (24, "They leave home."),
              (44, "10 minutes without anyone."))),
)}

# Real failures on request. Each one is a message to the device simulator (or, for the hub, a real crash);
# what happens next is the system's own reaction, not a script.
FAULTS: dict[str, dict[str, str]] = {
    "fan_power_cut": {"title": "Fan loses power",
                      "summary": "The fan process is killed. It restarts switched off, with a new boot number."},
    "fan_network_loss": {"title": "Fan loses its network (25 s)",
                         "summary": "The broker announces it offline; the hub refuses new commands for it."},
    "sensor_failure": {"title": "Main sensor fails (45 s)",
                       "summary": "Automation should carry on with the backup sensor."},
    "fan_crash_loop": {"title": "Fan keeps crashing",
                       "summary": "Five restarts in a row. The fan must stop trying and lock itself out."},
    "hub_crash": {"title": "Hub crashes",
                  "summary": "The hub process dies and is restarted. Devices keep their state meanwhile."},
}


def inject_fault(kind: str, _send_to_simulator: SimulatorLink) -> None:
    """Raises KeyError for an unknown kind and LookupError when the hub has no broker connection."""
    FAULTS[kind]
    if kind == "hub_crash":
        threading.Timer(0.5, os._exit, [1]).start()   # after the HTTP answer has left; no cleanup, like a real crash
        return
    if kind == "fan_power_cut":
        _send_to_simulator(rules.FAN_ID, {"action": "reboot"})
    elif kind == "fan_network_loss":
        _send_to_simulator(rules.FAN_ID, {"action": "silence", "seconds": 25})
    elif kind == "sensor_failure":
        _send_to_simulator(rules.SENSOR_ID, {"action": "silence", "seconds": 45})
    elif kind == "fan_crash_loop":
        def crash_repeatedly() -> None:
            for _ in range(5):
                _send_to_simulator(rules.FAN_ID, {"action": "reboot"})
                time.sleep(4)   # long enough for the fan to come back and listen again
        threading.Thread(target=crash_repeatedly, daemon=True).start()


_overriding_sensor = False


def is_overriding(device_id: str) -> bool:
    """True while a scenario owns the sensor: readings from the real one are then set aside."""
    return _overriding_sensor and device_id == rules.SENSOR_ID


class DemoRunner:
    def __init__(self, store: Storage, publish: Callable[[dict[str, Any]], None], speed: float = 1.0) -> None:
        self._store = store
        self._publish = publish
        self._speed = speed                     # > 1 only in tests, to replay a scenario faster than the screen needs
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.status: dict[str, Any] = {"type": "demo", "running": False}

    def catalogue(self) -> list[dict[str, Any]]:
        return [{"id": s.id, "title": s.title, "summary": s.summary, "durationSeconds": s.duration_s}
                for s in SCENARIOS.values()]

    def start(self, scenario_id: str, username: str) -> dict[str, Any]:
        scenario = SCENARIOS[scenario_id]
        with self._lock:
            self._halt()
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(scenario, username, self._stop), daemon=True)
            self._thread.start()
        return {"started": scenario.id}

    def stop(self) -> None:
        with self._lock:
            self._halt()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _halt(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._stop.set()
            self._thread.join(timeout=10)

    # ---- the scenario loop ---------------------------------------------------------------------------------
    def _run(self, scenario: Scenario, username: str, stop: threading.Event) -> None:
        global _overriding_sensor
        scale = TIME_SCALE * self._speed
        tick = TICK_S / self._speed
        temperature = START_TEMPERATURE_C
        user_off_sent = False
        try:
            _overriding_sensor = True
            rules.set_time_scale(scale)
            self._reset_room(stop, tick)
            automation.HOLD_EPOCH = clock.now()      # commands from before the scenario do not start a hold
            started = time.monotonic()
            while not stop.is_set():
                elapsed = (time.monotonic() - started) * self._speed
                if elapsed >= scenario.duration_s:
                    break
                present = any(start <= elapsed < end for start, end in scenario.presence)
                fan = self._store.get_device(rules.FAN_ID)
                fan_level = fan.state.level if fan is not None and fan.state.on else 0
                temperature += (EQUILIBRIUM_C[fan_level] - temperature) * DRIFT_PER_TICK
                sensor = self._store.get_device(rules.SENSOR_ID)
                self._store.update_telemetry(
                    rules.SENSOR_ID, time.time_ns() // 1000, int(time.time() * 1000),
                    DeviceState(on=True, level=1 if present else 0, temperatureC=round(temperature, 2), humidityPct=62.0),
                    boot_id=sensor.boot_id if sensor is not None else 0)   # same boot: this is not a restart
                if scenario.user_off_at_s is not None and not user_off_sent and elapsed >= scenario.user_off_at_s:
                    user_off_sent = True
                    self._user_switches_fan_off(username)
                automation.run(self._store)
                self._report(scenario, elapsed, temperature, present, fan_level, running=True)
                stop.wait(tick)
        finally:
            rules.set_time_scale(1.0)
            automation.HOLD_EPOCH = None
            automation.reset_home(self._store)       # the live system starts its own, real-time dwell from scratch
            _overriding_sensor = False
            self._report(scenario, scenario.duration_s, temperature, False, None, running=False)

    def _reset_room(self, stop: threading.Event, tick: float) -> None:
        """Every scenario starts from the same picture: fan off, nobody home, no manual choices."""
        fan = self._store.get_device(rules.FAN_ID)
        if fan is not None and fan.online and fan.state.on and fan.state.mode != "fault_lockout":
            self._store.add_command(CommandRecord(device_id=fan.id, command="setLevel", level=0,
                                                  actor="automation", reason="demo_reset"))
            deadline = time.monotonic() + 4.0
            while self._store.list_pending_commands(fan.id, limit=1) and time.monotonic() < deadline and not stop.is_set():
                stop.wait(tick / 4)
        automation.reset_home(self._store)

    def _user_switches_fan_off(self, username: str) -> None:
        command = CommandRecord(device_id=rules.FAN_ID, command="off", actor="user", requested_by=f"{username} (demo)")
        self._store.add_command(command)
        self._store.add_event(Event(type="command_requested", device_id=command.device_id, message="off requested",
                                    details={"commandId": command.id, "actor": "user", "requestedBy": command.requested_by}))

    def _report(self, scenario: Scenario, elapsed: float, temperature: float, present: bool,
                fan_level: int | None, running: bool) -> None:
        note = next((text for at, text in reversed(scenario.notes) if at <= elapsed), "")
        self.status = {
            "type": "demo", "running": running, "scenario": scenario.id, "title": scenario.title,
            "elapsedSeconds": round(min(elapsed, scenario.duration_s), 1), "durationSeconds": scenario.duration_s,
            "note": note if running else "Finished. The live sensor is back in charge.",
            "temperatureC": round(temperature, 2), "present": present, "fanLevel": fan_level,
            "timeScale": TIME_SCALE, "dwellSeconds": rules.timing.dwell_s if running else None,
        }
        self._publish(self.status)
