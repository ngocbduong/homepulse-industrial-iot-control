"""The demo scenarios, replayed 10x faster against the real automation with a stand-in for the fan runtime."""
from __future__ import annotations

import threading
import time

from app.application import automation, demo
from app.domain import rules
from app.domain.rules import timing
from test_api import GW, ack, fresh_client, telemetry

FAN = "fan-livingroom-01"


def play(scenario_id: str) -> tuple[list[tuple], list[str], list[dict]]:
    """Returns (fan commands as (actor, command, level, reason), home transitions, demo status frames)."""
    client = fresh_client()
    import app.main as main

    client.post("/api/telemetry", json=telemetry(1, device=FAN, on=False, level=0, mode="off"), headers=GW)
    frames: list[dict] = []
    runner = demo.DemoRunner(main.store, lambda message: frames.append(message) if message["type"] == "demo" else None,
                             speed=10.0)
    seen: list[tuple] = []
    done = threading.Event()

    def fan_runtime() -> None:   # confirms whatever it is asked, like the C++ device does for valid commands
        while not done.is_set():
            for command in client.get(f"/api/devices/{FAN}/commands/pending", headers=GW).json():
                level = {"on": 1, "off": 0}.get(command["command"], command["level"])
                seen.append((command["actor"], command["command"], command["level"], command["reason"]))
                ack(client, command["id"], {"accepted": True, "state": {
                    "on": level > 0, "level": level, "powerW": 0, "mode": "running" if level else "off"}})
            time.sleep(0.02)

    worker = threading.Thread(target=fan_runtime, daemon=True)
    worker.start()
    runner.start(scenario_id, "owner")
    runner.join(timeout=30)
    done.set()
    worker.join()
    transitions = [e["details"]["to"] for e in reversed(client.get("/api/events?limit=100").json())
                   if e["type"] == "home_state_changed"]
    return seen, transitions, frames


def test_stay_scenario_raises_the_fan_after_the_dwell_then_reduces_it() -> None:
    commands, transitions, frames = play("stay")
    assert [(c[2], c[3]) for c in commands] == [(2, "hot"), (1, "cooled_down")]
    assert transitions == ["arriving", "home"]
    assert frames[-1]["running"] is False
    assert min(f["temperatureC"] for f in frames) <= rules.COOL_TEMPERATURE_C


def test_leave_again_scenario_switches_nothing_on() -> None:
    commands, transitions, _ = play("leave_again")
    assert commands == []
    assert transitions == ["arriving", "away"]


def test_manual_off_scenario_is_respected_until_the_person_has_left() -> None:
    commands, transitions, frames = play("manual_off")
    assert [(c[0], c[2], c[3]) for c in commands] == [
        ("automation", 2, "hot"), ("user", None, None), ("automation", 2, "hot")]
    assert transitions == ["arriving", "home", "away", "arriving", "home"]
    assert frames[0]["elapsedSeconds"] < frames[0]["userOffAtSeconds"]   # announced ahead: the 3D view needs time to walk


def test_everyone_leaves_scenario_stops_the_fan() -> None:
    commands, transitions, _ = play("everyone_leaves")
    assert [(c[2], c[3]) for c in commands][-1] == (rules.fan_level_when_nobody_home(2), "nobody_home")
    assert transitions[-1] == "away"


def test_demo_restores_real_time_and_releases_the_sensor() -> None:
    play("leave_again")
    assert timing == rules.REAL_TIMING
    assert automation.HOLD_EPOCH is None
    assert automation.SIMULATED_SENSOR is None


def test_a_demo_never_releases_a_fault_lockout() -> None:
    client = fresh_client()
    import app.main as main

    locked = telemetry(1, device=FAN, on=False, level=0, mode="fault_lockout", fault="over_temperature")
    assert client.post("/api/telemetry", json=locked, headers=GW).status_code == 202
    runner = demo.DemoRunner(main.store, lambda _message: None, speed=20.0)
    runner.start("manual_off", "member1")
    runner.join(timeout=30)
    assert main.store.last_command_time(FAN) is None                      # nothing at all was sent to the fan
    assert [e for e in client.get("/api/events?limit=100").json() if e["type"] == "demo_step_refused"]


def test_demo_needs_permission_and_a_known_scenario() -> None:
    from test_api import add_user

    owner = fresh_client()
    assert add_user(owner, "guest1", "guest").post("/api/demo/stay").status_code == 403
    assert owner.post("/api/demo/nope").status_code == 404
    assert {s["id"] for s in owner.get("/api/demo").json()["scenarios"]} == set(demo.SCENARIOS)
