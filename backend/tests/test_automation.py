"""Home-state and fan automation: every rule and every edge case found by probing v0.3's AUTO-01."""
from __future__ import annotations

import pytest

from app.domain import clock, rules
from app.domain.rules import FanContext, desired_fan_level, next_home_state, timing
from test_api import GW, ack, add_user, fresh_client, telemetry

FAN = "fan-livingroom-01"
SENSOR = "sensor-livingroom-01"


class Home:
    """Drives a hub through sensor reports and time, the way the real devices would."""

    def __init__(self) -> None:
        self.client = fresh_client()
        self.sequence = 0
        self.fan(on=False, level=0)

    def _send(self, body: dict) -> list[dict]:
        response = self.client.post("/api/telemetry", json=body, headers=GW)
        assert response.status_code == 202, response.text
        return response.json()["automationCommands"]

    def sensor(self, temperature: float, present: bool) -> list[dict]:
        self.sequence += 1
        return self._send(telemetry(self.sequence, temperature=temperature, level=1 if present else 0))

    def fan(self, **state) -> list[dict]:
        self.sequence += 1
        return self._send(telemetry(self.sequence, device=FAN, **{"mode": "running" if state.get("on") else "off", **state}))

    def confirm(self, command: dict, accepted: bool = True) -> list[dict]:
        level = command["level"] or 0
        state = {"on": level > 0, "level": level, "powerW": 8 + 6.8 * level if level else 0,
                 "mode": "running" if level else "off"} if accepted else {"on": False, "level": 0}
        response = ack(self.client, command["id"], {"accepted": accepted, "state": state,
                                                    "reason": None if accepted else "refused"})
        assert response.status_code == 200, response.text
        return response.json()["automationCommands"]

    def user(self, body: dict) -> list[dict]:
        """A person presses a button and the device confirms it."""
        command = self.client.post(f"/api/devices/{FAN}/commands", json=body).json()
        if command["command"] != "setLevel":
            command["level"] = 1 if command["command"] == "on" else 0
        return self.confirm(command)

    def state(self) -> str:
        return self.client.get("/api/overview").json()["home"]["state"]

    def fan_level(self) -> int:
        fan = next(d for d in self.client.get("/api/devices").json() if d["id"] == FAN)
        return fan["state"]["level"] if fan["state"]["on"] else 0

    def settle_in(self, temperature: float) -> list[dict]:
        """Someone arrives and stays past the dwell. Returns what automation does at that moment."""
        assert self.sensor(temperature, present=True) == []
        clock.advance(timing.dwell_s)
        return self.sensor(temperature, present=True)

    def events(self, event_type: str) -> list[dict]:
        return [e for e in self.client.get("/api/events?limit=100").json() if e["type"] == event_type]


# ---- arriving, staying, leaving ----------------------------------------------------------------------------
def test_arrival_does_not_start_the_fan_until_the_dwell_has_passed() -> None:
    home = Home()
    assert home.sensor(29.5, present=True) == []
    assert home.state() == "arriving"
    clock.advance(timing.dwell_s - 5)
    assert home.sensor(29.5, present=True) == []            # still only a visitor
    clock.advance(5)
    commands = home.sensor(29.5, present=True)
    assert home.state() == "home"
    assert [(c["command"], c["level"], c["actor"], c["reason"]) for c in commands] == [("setLevel", 2, "automation", "hot")]


def test_someone_who_comes_in_and_leaves_again_switches_nothing_on() -> None:
    home = Home()
    home.sensor(29.5, present=True)
    clock.advance(timing.arrival_grace_s + 1)
    assert home.sensor(29.5, present=False) == []
    assert home.state() == "away"
    # A second visit starts its own dwell from zero: the first one does not count towards it.
    clock.advance(timing.dwell_s)
    assert home.sensor(29.5, present=True) == []
    assert home.state() == "arriving"


def test_a_brief_gap_in_motion_does_not_cancel_an_arrival() -> None:
    home = Home()
    home.sensor(29.5, present=True)
    clock.advance(timing.arrival_grace_s - 10)
    home.sensor(29.5, present=False)                         # sitting still for a moment
    assert home.state() == "arriving"


def test_empty_home_switches_the_fan_off_and_does_not_restart_it() -> None:
    home = Home()
    home.confirm(home.settle_in(29.5)[0])
    assert home.fan_level() == 2
    clock.advance(timing.away_after_s + 1)
    commands = home.sensor(29.5, present=False)
    assert home.state() == "away"
    assert [(c["level"], c["reason"]) for c in commands] == [(rules.fan_level_when_nobody_home(2), "nobody_home")]
    home.confirm(commands[0])
    clock.advance(timing.min_hold_s + 1)
    assert home.sensor(29.5, present=False) == []            # hot but empty: stays off


# ---- cooling down ------------------------------------------------------------------------------------------
def test_fan_is_reduced_not_switched_off_when_the_room_has_cooled() -> None:
    home = Home()
    home.confirm(home.settle_in(29.5)[0])
    assert home.sensor(26.5, present=True) == []             # inside the hold after the last command
    clock.advance(timing.min_hold_s + 1)
    commands = home.sensor(26.5, present=True)
    assert [(c["level"], c["reason"]) for c in commands] == [(1, "cooled_down")]
    home.confirm(commands[0])
    clock.advance(timing.min_hold_s + 1)
    assert home.sensor(26.5, present=True) == []             # already at 1: never goes to 0 because of temperature
    assert home.fan_level() == 1


def test_temperature_between_the_thresholds_changes_nothing() -> None:
    home = Home()
    home.confirm(home.settle_in(29.5)[0])
    clock.advance(timing.min_hold_s + 1)
    assert home.sensor(28.0, present=True) == []             # 27 < t < 29: no flapping around one threshold
    assert home.fan_level() == 2


# ---- the user's hand wins ----------------------------------------------------------------------------------
def test_manual_off_is_respected_until_everyone_leaves_then_automation_returns() -> None:
    home = Home()
    home.confirm(home.settle_in(29.5)[0])
    assert home.user({"command": "off"}) == []
    clock.advance(timing.min_hold_s + 60)
    assert home.sensor(29.5, present=True) == []             # hot and occupied, but the user said off
    assert home.client.get("/api/overview").json()["automationOverrides"] == {FAN: "suspended"}

    clock.advance(timing.away_after_s + 1)
    home.sensor(29.5, present=False)                          # everyone left
    assert home.state() == "away"
    assert home.client.get("/api/overview").json()["automationOverrides"] == {}

    commands = home.settle_in(29.5)                           # they come back and stay
    assert [(c["level"], c["reason"]) for c in commands] == [(2, "hot")]


def test_manual_on_lets_automation_manage_the_fan_without_waiting_for_the_dwell() -> None:
    home = Home()                                             # nobody sensed at all: state is "away"
    assert home.user({"command": "setLevel", "level": 3}) == []
    assert home.sensor(26.0, present=False) == []             # hold: the user's choice stands for now
    clock.advance(timing.min_hold_s + 1)
    commands = home.sensor(26.0, present=False)
    assert home.state() == "away"
    assert [(c["level"], c["reason"]) for c in commands] == [(1, "cooled_down")]   # reduced, and not "nobody_home"


def test_automation_never_lowers_a_speed_the_user_chose_while_the_room_is_hot() -> None:
    home = Home()
    home.user({"command": "setLevel", "level": 3})
    clock.advance(timing.min_hold_s + 1)
    assert home.sensor(30.0, present=True) == []
    assert home.fan_level() == 3


def test_resume_button_hands_the_fan_back_to_automation() -> None:
    home = Home()
    home.confirm(home.settle_in(29.5)[0])
    home.user({"command": "off"})
    assert home.client.delete(f"/api/devices/{FAN}/automation-override").status_code == 204
    clock.advance(timing.min_hold_s + 1)
    assert [(c["level"]) for c in home.sensor(29.5, present=True)] == [2]


def test_guest_cannot_resume_automation() -> None:
    home = Home()
    guest = add_user(home.client, "guest1", "guest")
    assert guest.delete(f"/api/devices/{FAN}/automation-override").status_code == 403


# ---- things that must not cause a loop or a wrong decision ---------------------------------------------------
def test_fault_lockout_is_left_alone() -> None:
    home = Home()
    home.fan(on=False, level=0, mode="fault_lockout", fault="over_temperature")
    assert home.settle_in(29.5) == []
    for _ in range(5):
        assert home.sensor(29.5, present=True) == []


def test_refused_command_is_not_repeated_within_the_hold() -> None:
    home = Home()
    assert home.confirm(home.settle_in(29.5)[0], accepted=False) == []
    for _ in range(5):
        assert home.sensor(29.5, present=True) == []
    clock.advance(timing.min_hold_s + 1)
    assert len(home.sensor(29.5, present=True)) == 1          # one retry per hold period, not one per report


def test_only_one_command_is_pending_at_a_time() -> None:
    home = Home()
    assert len(home.settle_in(29.5)) == 1
    clock.advance(timing.min_hold_s + 1)
    assert home.sensor(29.5, present=True) == []              # the first one has not been answered yet


def test_stale_sensor_reading_is_not_acted_on_and_is_reported_once() -> None:
    home = Home()
    home.settle_in(28.0)                                      # at home, comfortable, fan off
    home.user({"command": "setLevel", "level": 1})            # engaged, so only temperature could raise it
    assert home.sensor(29.5, present=True) == []              # last thing the sensor says before it dies (in hold)
    clock.advance(timing.min_hold_s + 1)                  # sensor silent for longer than STALE_AFTER_S
    for _ in range(3):
        assert home.client.post("/api/automations/evaluate").json()["commands"] == []
    assert len(home.events("automation_paused")) == 1


def test_offline_fan_gets_no_commands() -> None:
    home = Home()
    home.client.post("/api/maintenance/offline-scan?seconds=10")   # nothing is that old yet
    clock.advance(30)
    home.sensor(29.5, present=True)
    home.client.post("/api/maintenance/offline-scan?seconds=10")   # the fan has been silent for 30 s
    clock.advance(timing.dwell_s)
    assert home.sensor(29.5, present=True) == []


def test_home_state_changes_are_in_the_audit_trail() -> None:
    home = Home()
    home.settle_in(28.0)
    assert [e["details"]["to"] for e in reversed(home.events("home_state_changed"))] == ["arriving", "home"]


# ---- the pure rules, one line each --------------------------------------------------------------------------
BASE = dict(home="home", override=None, fan_available=True, fan_level=0, has_pending_command=False,
            hold_remaining_s=0.0, temperature_c=29.5, reading_fresh=True)


@pytest.mark.parametrize("changes, expected", [
    ({}, (2, "hot")),
    ({"fan_level": 2}, (None, "idle")),
    ({"fan_level": 3, "temperature_c": 27.0}, (1, "cooled_down")),
    ({"fan_level": 1, "temperature_c": 20.0}, (None, "idle")),
    ({"fan_level": 0, "temperature_c": 20.0}, (None, "idle")),
    ({"temperature_c": 28.9}, (None, "comfort_band")),
    ({"home": "arriving"}, (None, "waiting_for_dwell")),
    ({"home": "arriving", "override": "engaged"}, (2, "hot")),
    ({"home": "away", "fan_level": 0}, (None, "idle")),
    ({"override": "suspended"}, (None, "manual_off_respected")),
    ({"hold_remaining_s": 1.0}, (None, "hold")),
    ({"has_pending_command": True}, (None, "command_pending")),
    ({"fan_available": False}, (None, "fan_unavailable")),
    ({"reading_fresh": False}, (None, "stale_reading")),
    ({"temperature_c": None}, (None, "stale_reading")),
])
def test_desired_fan_level(changes: dict, expected: tuple) -> None:
    assert desired_fan_level(FanContext(**{**BASE, **changes})) == expected


@pytest.mark.parametrize("state, in_state, since_presence, expected", [
    ("away", 0, None, "away"),
    ("away", 0, 0, "arriving"),
    ("away", 0, 30, "away"),                                  # old motion does not start an arrival
    ("arriving", timing.dwell_s - 1, 0, "arriving"),
    ("arriving", timing.dwell_s, 0, "home"),
    ("arriving", 10, timing.arrival_grace_s + 1, "away"),
    ("home", 9999, timing.away_after_s, "home"),
    ("home", 9999, timing.away_after_s + 1, "away"),
])
def test_next_home_state(state: str, in_state: float, since_presence: float | None, expected: str) -> None:
    assert next_home_state(state, in_state, since_presence) == expected


# ---- switched on by hand while nobody is home ----------------------------------------------------------------
def test_a_fan_switched_on_in_an_empty_home_is_taken_back_when_nobody_comes() -> None:
    home = Home()
    home.sensor(28.0, present=False)
    home.user({"command": "setLevel", "level": 3})
    clock.advance(timing.unattended_s - 5)
    home.fan(on=True, level=3)
    assert home.sensor(28.0, present=False) == []                        # may still be on the way home
    clock.advance(5)
    commands = home.sensor(28.0, present=False)
    assert [(c["level"], c["reason"]) for c in commands] == [(0, "nobody_home")]


def test_asking_again_restarts_the_unattended_time() -> None:
    home = Home()
    home.sensor(28.0, present=False)
    home.user({"command": "setLevel", "level": 3})
    clock.advance(timing.unattended_s - 60)
    home.user({"command": "setLevel", "level": 2})
    clock.advance(120)
    home.fan(on=True, level=2)
    assert home.sensor(28.0, present=False) == []


def test_someone_coming_home_keeps_the_fan_that_was_switched_on_for_them() -> None:
    home = Home()
    home.sensor(28.0, present=False)
    home.user({"command": "setLevel", "level": 3})
    clock.advance(timing.unattended_s - 60)
    home.sensor(28.0, present=True)
    clock.advance(120)
    home.fan(on=True, level=3)
    assert home.sensor(28.0, present=True) == []
    assert home.fan_level() == 3


def test_unknown_presence_does_not_count_as_nobody() -> None:
    home = Home()
    home.sensor(28.0, present=False)
    home.user({"command": "setLevel", "level": 3})
    clock.advance(timing.unattended_s + 60)                               # and the room sensors have gone silent
    assert home.fan(on=True, level=3, temperatureC=28.0) == []
