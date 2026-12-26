"""What the hub does when things break: restarts, lost connections, late commands, failed sensors."""
from __future__ import annotations

import time
from pathlib import Path

from app.application import automation, services
from app.domain import clock, rules
from app.domain.models import COMMAND_TTL_S, DeviceState
from app.domain.rules import timing
from test_api import GW, ack, fresh_client, telemetry
from test_automation import FAN, SENSOR, Home

BACKUP = rules.BACKUP_SENSOR_ID
PLUG = "plug-demo-01"


def report(client, sequence: int, device: str, boot: int, **state):
    body = telemetry(sequence, device=device, **state)
    body["bootId"] = boot
    return client.post("/api/telemetry", json=body, headers=GW)


def events(client, event_type: str) -> list[dict]:
    return [e for e in client.get("/api/events?limit=100").json() if e["type"] == event_type]


def device(client, device_id: str) -> dict:
    return next(d for d in client.get("/api/devices").json() if d["id"] == device_id)


# ---- device power loss: bootId -----------------------------------------------------------------------------
def test_restarted_device_is_accepted_even_though_its_sequence_starts_again() -> None:
    client = fresh_client()
    for sequence in (1, 2, 3):
        assert report(client, sequence, FAN, boot=7, on=True, level=2).status_code == 202
    # Power cut. The fan comes back switched off, counting its messages from 1 again, with the next boot number.
    assert report(client, 1, FAN, boot=8, on=False, level=0, mode="off").status_code == 202
    fan = next(d for d in client.get("/api/devices").json() if d["id"] == FAN)
    assert (fan["online"], fan["state"]["on"], fan["boot_id"]) == (True, False, 8)
    assert [e["severity"] for e in events(client, "device_restarted")] == ["warning"]


def test_same_boot_same_sequence_is_still_a_duplicate() -> None:
    client = fresh_client()
    body = {**telemetry(1, device=FAN), "bootId": 7}
    assert client.post("/api/telemetry", json=body, headers=GW).status_code == 202
    assert client.post("/api/telemetry", json=body, headers=GW).status_code == 409   # QoS 1 redelivers the same bytes


def test_a_device_that_lost_its_boot_counter_is_still_heard() -> None:
    client = fresh_client()
    long_ago = int(time.time() * 1000) - 3_600_000
    for sequence in (1, 2, 3):
        old = {**telemetry(sequence, device=FAN, on=False, level=0), "bootId": 1, "timestampMs": long_ago + sequence}
        assert client.post("/api/telemetry", json=old, headers=GW).status_code == 202
    # Flash erased or board replaced: boot 1, sequence 1 again, and this time the fan is running.
    assert report(client, 1, FAN, boot=1, on=True, level=3).status_code == 202
    assert device(client, FAN)["state"]["level"] == 3


def test_a_device_without_the_real_time_is_still_heard() -> None:
    client = fresh_client()
    body = {**telemetry(1, device=FAN, on=True, level=2), "bootId": 1, "timestampMs": 5_000}   # five seconds after 1970
    assert client.post("/api/telemetry", json=body, headers=GW).status_code == 202
    stamped = client.get(f"/api/devices/{FAN}/telemetry").json()[-1]["timestampMs"]
    assert abs(stamped - time.time() * 1000) < 60_000                     # the hub's time of arrival


def test_an_overheated_fan_is_heard_together_with_its_lockout() -> None:
    client = fresh_client()
    hot = {"on": False, "level": 0, "temperatureC": 95.0, "mode": "fault_lockout", "fault": "over_temperature"}
    assert report(client, 1, FAN, boot=1, **hot).status_code == 202
    assert device(client, FAN)["state"]["fault"] == "over_temperature"
    assert report(client, 2, FAN, boot=1, temperatureC=900.0).status_code == 422      # nonsense is still refused


def test_a_main_sensor_without_a_temperature_hands_over_to_the_backup() -> None:
    client = fresh_client()
    import app.main as main

    report(client, 1, SENSOR, boot=1, temperatureC=None, level=1)
    report(client, 1, BACKUP, boot=1, temperatureC=30.0, level=0)
    reading = automation.read_room(main.store, clock.now())
    assert (reading.temperature_c, reading.source) == (30.0, BACKUP)
    assert reading.present is True                                       # the main sensor can still see people


def test_no_temperature_anywhere_keeps_the_presence_that_is_known() -> None:
    client = fresh_client()
    import app.main as main

    report(client, 1, FAN, boot=1, temperatureC=None)
    report(client, 1, SENSOR, boot=1, temperatureC=None, level=1)
    reading = automation.read_room(main.store, clock.now())
    assert (reading.temperature_c, reading.present, reading.source) == (None, True, SENSOR)


def test_repeated_restarts_raise_a_critical_alert() -> None:
    client = fresh_client()
    for boot in (1, 2, 3, 4):
        report(client, 1, PLUG, boot=boot)
    assert [e["severity"] for e in reversed(events(client, "device_restarted"))] == ["warning", "warning", "critical"]


def test_power_returning_restarts_the_home_from_empty() -> None:
    home = Home()
    home.confirm(home.settle_in(29.5)[0])
    assert home.state() == "home"
    report(home.client, 1, FAN, boot=1, on=True, level=2)
    assert events(home.client, "home_state_reset") == []                      # a first boot number is not a restart
    report(home.client, 1, FAN, boot=2, on=False, level=0, mode="off")       # power cut: the fan rebooted
    assert len(events(home.client, "home_state_reset")) == 1
    assert home.state() == "arriving"                                         # sensed again from scratch, dwell restarted
    assert home.sensor(29.5, present=True) == []                              # hot and present, yet no instant restart
    clock.advance(timing.dwell_s)
    assert [c["level"] for c in home.sensor(29.5, present=True)] == [2]


def test_boot_loop_fault_is_shown_like_any_other_lockout() -> None:
    client = fresh_client()
    assert report(client, 1, FAN, boot=9, on=False, level=0, mode="fault_lockout", fault="boot_loop").status_code == 202
    fan = next(d for d in client.get("/api/devices").json() if d["id"] == FAN)
    assert fan["state"]["fault"] == "boot_loop"


# ---- late commands -----------------------------------------------------------------------------------------
def test_unanswered_command_is_cancelled_and_never_dispatched_late() -> None:
    client = fresh_client()
    command = client.post(f"/api/devices/{PLUG}/commands", json={"command": "on"}).json()
    assert command["expires_at_ms"] > 0
    clock.advance(COMMAND_TTL_S - 1)
    assert [c["id"] for c in client.get("/api/internal/commands/pending", headers=GW).json()] == [command["id"]]
    clock.advance(2)
    assert client.get("/api/internal/commands/pending", headers=GW).json() == []
    assert [e["details"]["commandId"] for e in events(client, "command_timed_out")] == [command["id"]]
    # The device answering after all changes nothing: the wish was withdrawn.
    assert ack(client, command["id"], {"accepted": True, "state": {"on": True, "powerW": 60}}).status_code == 409
    plug = next(d for d in client.get("/api/devices").json() if d["id"] == PLUG)
    assert plug["state"]["on"] is False


def test_device_reporting_expired_is_recorded_as_a_refusal() -> None:
    client = fresh_client()
    command = client.post(f"/api/devices/{PLUG}/commands", json={"command": "on"}).json()
    response = ack(client, command["id"], {"accepted": False, "reason": "expired", "state": {"on": False}})
    assert response.json()["status"] == "rejected"


# ---- lost connection ---------------------------------------------------------------------------------------
def test_broker_reports_a_lost_device_and_the_hub_refuses_commands_for_it() -> None:
    client = fresh_client()
    assert client.post(f"/api/devices/{PLUG}/status", json={"online": False, "bootId": 1}, headers=GW).status_code == 204
    plug = next(d for d in client.get("/api/devices").json() if d["id"] == PLUG)
    assert plug["online"] is False
    refused = client.post(f"/api/devices/{PLUG}/commands", json={"command": "on"})
    assert (refused.status_code, "offline" in refused.json()["detail"]) == (409, True)
    assert client.get("/api/internal/commands/pending", headers=GW).json() == []      # nothing was queued

    client.post(f"/api/devices/{PLUG}/status", json={"online": True}, headers=GW)
    assert client.post(f"/api/devices/{PLUG}/commands", json={"command": "on"}).status_code == 202
    assert [e["type"] for e in reversed(client.get("/api/events?limit=100").json())
            if e["type"] in ("device_offline", "device_online")] == ["device_offline", "device_online"]


def test_repeated_status_messages_are_quiet() -> None:
    client = fresh_client()
    for _ in range(3):
        client.post(f"/api/devices/{PLUG}/status", json={"online": False}, headers=GW)
    assert len(events(client, "device_offline")) == 1


# ---- sensor redundancy -------------------------------------------------------------------------------------
def test_backup_sensor_takes_over_when_the_main_one_stops() -> None:
    home = Home()
    home.confirm(home.settle_in(29.5)[0])                                   # at home, fan at 2
    clock.advance(timing.min_hold_s + 1)                                # main sensor has been silent all this time
    commands = report(home.client, 1, BACKUP, boot=1, level=1, temperature=26.0).json()["automationCommands"]
    assert home.state() == "home"                                           # presence still known, from the backup
    assert [(c["level"], c["reason"]) for c in commands] == [(1, "cooled_down")]
    assert [e["details"]["to"] for e in events(home.client, "sensing_source_changed")] == [BACKUP]

    home.sensor(26.0, present=True)                                         # main sensor returns
    assert [e["details"]["to"] for e in reversed(events(home.client, "sensing_source_changed"))] == [BACKUP, SENSOR]


def test_without_any_presence_sensor_the_home_state_is_frozen_and_the_fan_keeps_running() -> None:
    home = Home()
    home.confirm(home.settle_in(29.5)[0])
    clock.advance(timing.away_after_s + 60)                             # both room sensors dead for 11 minutes
    home.fan(on=True, level=2, temperature=29.5)                            # only the fan itself still reports
    assert home.client.post("/api/automations/evaluate").json()["commands"] == []
    assert home.state() == "home"                                           # NOT "away": nobody can tell
    assert home.fan_level() == 2
    assert [e["details"]["to"] for e in events(home.client, "sensing_source_changed")] == [FAN]


def test_fan_temperature_still_drives_the_cool_down_when_room_sensors_are_gone() -> None:
    home = Home()
    home.confirm(home.settle_in(29.5)[0])
    clock.advance(timing.min_hold_s + 1)
    commands = home.fan(on=True, level=2, temperature=26.0)
    assert [(c["level"], c["reason"]) for c in commands] == [(1, "cooled_down")]


# ---- hub power loss ----------------------------------------------------------------------------------------
def test_hub_start_treats_the_home_as_empty() -> None:
    import importlib

    import app.main as main

    home = Home()
    home.settle_in(28.0)
    assert home.state() == "home"
    main.store.close()
    importlib.reload(main)                                                  # same database, new hub process
    assert main.store.get_home()[0] == "away"


# ---- who is allowed to answer --------------------------------------------------------------------------------
def test_only_the_device_a_command_was_sent_to_may_answer_it() -> None:
    client = fresh_client()
    command = client.post(f"/api/devices/{PLUG}/commands", json={"command": "on"}).json()
    body = {"accepted": True, "state": {"on": True, "powerW": 60}}
    # The light (taken over, say) answers the plug's command. The gateway passes on the topic's device id.
    forged = client.post(f"/api/commands/{command['id']}/acknowledge?device_id=light-desk-01", json=body, headers=GW)
    assert forged.status_code == 403
    assert [e["severity"] for e in events(client, "security_ack_wrong_device")] == ["critical"]
    plug = next(d for d in client.get("/api/devices").json() if d["id"] == PLUG)
    assert plug["state"]["on"] is False                                       # nothing changed
    genuine = client.post(f"/api/commands/{command['id']}/acknowledge?device_id={PLUG}", json=body, headers=GW)
    assert genuine.status_code == 200                                         # the command was still pending


# ---- storage that lasts --------------------------------------------------------------------------------------
def test_old_telemetry_is_removed_in_batches_and_recent_telemetry_is_kept(monkeypatch) -> None:
    client = fresh_client()
    import app.main as main

    monkeypatch.setattr(main.store, "PURGE_BATCH", 2)
    for sequence in range(1, 6):
        report(client, sequence, FAN, boot=1)
    clock.advance(services.TELEMETRY_KEPT_FOR.total_seconds() - 3600)
    assert services.purge_old_telemetry(main.store) == 0
    clock.advance(7200)
    main.store.update_telemetry(FAN, 6, int(clock.now().timestamp() * 1000), DeviceState(), 1)
    assert services.purge_old_telemetry(main.store) == 5 + 3              # the three from fresh_client() as well
    assert [r["sequence"] for r in client.get(f"/api/devices/{FAN}/telemetry").json()] == [6]
    assert client.get("/api/events").json()                               # the audit trail is not touched


def test_the_write_ahead_log_stays_in_use_between_calls() -> None:
    fresh_client()
    import app.main as main

    main.store.list_devices()
    assert Path(main.store.database_path + "-wal").exists()
