"""Use cases: one function per thing the hub does when something arrives or time passes.

No HTTP, no MQTT and no SQL here. Failures are raised as domain errors; each adapter decides how to report them.
"""
from __future__ import annotations

from datetime import timedelta

from ..domain import clock, rules
from ..domain.errors import (AnswerFromWrongDevice, CommandNotPending, DeviceOffline, InvalidReading, NotAllowed,
                             UnknownCommand, UnknownDevice, UnsupportedCommand)
from ..domain.models import CommandAcknowledgement, CommandRecord, Event, TelemetryIn
from . import automation
from .ports import Storage

# Outside this the number is nonsense. It is deliberately wider than any safe temperature: a device that overheats must
# still be heard, because the same report carries its fault lockout.
PLAUSIBLE_TEMPERATURE_C = (-40.0, 150.0)
RESTART_ALERT_COUNT = 3
TELEMETRY_KEPT_FOR = timedelta(days=7)
RESTART_ALERT_WINDOW = timedelta(minutes=10)


# ---- reports from devices ---------------------------------------------------------------------------------
def validate_telemetry(store: Storage, telemetry: TelemetryIn) -> None:
    if store.get_device(telemetry.device_id) is None:
        raise UnknownDevice("unknown device")
    lowest, highest = PLAUSIBLE_TEMPERATURE_C
    if telemetry.state.temperature_c is not None and not lowest <= telemetry.state.temperature_c <= highest:
        raise InvalidReading("temperature out of supported range")
    if telemetry.state.humidity_pct is not None and not 0 <= telemetry.state.humidity_pct <= 100:
        raise InvalidReading("humidity out of supported range")
    if telemetry.state.power_w > 3_500:
        raise InvalidReading("power exceeds demo safety boundary")


def ingest_telemetry(store: Storage, telemetry: TelemetryIn) -> None:
    validate_telemetry(store, telemetry)
    if telemetry.device_id == automation.SIMULATED_SENSOR:
        return   # a demo scenario is playing the sensor's part; the real reading is set aside meanwhile
    # Telemetry is not written to the audit trail: one row every two seconds per device buries the alerts
    # people need to read. Realtime clients receive it through Storage.on_change instead.
    rebooted = store.update_telemetry(telemetry.device_id, telemetry.sequence, telemetry.timestamp_ms,
                                      telemetry.state, telemetry.boot_id)
    if rebooted:
        _device_restarted(store, telemetry.device_id, telemetry.boot_id)


def _device_restarted(store: Storage, device_id: str, boot_id: int) -> None:
    window_start = (clock.now() - RESTART_ALERT_WINDOW).isoformat()
    restarts = store.count_events_since("device_restarted", device_id, window_start) + 1
    repeated = restarts >= RESTART_ALERT_COUNT
    store.add_event(Event(
        type="device_restarted", severity="critical" if repeated else "warning", device_id=device_id,
        message=(f"Restarted {restarts} times in {int(RESTART_ALERT_WINDOW.total_seconds() / 60)} minutes: it needs attention"
                 if repeated else "Restarted (power or a crash). It came back switched off."),
        details={"bootId": boot_id, "restartsInWindow": restarts}))
    if device_id in (rules.SENSOR_ID, rules.FAN_ID):
        # Power came back: nothing is assumed about who is home. Start again from the sensor.
        automation.reset_home(store)
        store.add_event(Event(type="home_state_reset", device_id=device_id,
                              message="After the restart the home is treated as empty until the sensor says otherwise"))


def device_connection_changed(store: Storage, device_id: str, online: bool) -> None:
    if store.get_device(device_id) is None:
        raise UnknownDevice("unknown device")
    if store.set_device_online(device_id, online):
        store.add_event(Event(
            type="device_online" if online else "device_offline", severity="info" if online else "warning",
            device_id=device_id,
            message="Connected again" if online else "Lost its connection (reported by the broker)"))


def acknowledge_command(store: Storage, command_id: str, acknowledgement: CommandAcknowledgement,
                        from_device: str | None = None) -> list[CommandRecord]:
    """Records a device's answer. `from_device` is who actually sent it, taken from the MQTT topic."""
    command = store.get_command(command_id)
    if command is None:
        raise UnknownCommand("unknown command")
    if from_device is not None and command.device_id != from_device:
        store.add_event(Event(
            type="security_ack_wrong_device", severity="critical", device_id=from_device,
            message="A device tried to answer a command that was sent to a different device",
            details={"commandId": command_id, "claimedBy": from_device, "belongsTo": command.device_id}))
        raise AnswerFromWrongDevice("this command was sent to a different device")
    status = "acknowledged" if acknowledgement.accepted else "rejected"
    if not store.resolve_pending_command(command_id, status):
        raise CommandNotPending("command is no longer pending")
    store.on_change({"type": "command_status", "commandId": command_id, "deviceId": command.device_id,
                     "command": command.command, "level": command.level, "actor": command.actor,
                     "status": status, "reason": acknowledgement.reason})
    if acknowledgement.accepted:
        store.update_device_state(command.device_id, acknowledgement.state)
    store.add_event(Event(type="command_acknowledged" if acknowledgement.accepted else "command_rejected",
                          device_id=command.device_id, severity="info" if acknowledgement.accepted else "warning",
                          message=f"Command {command.command} {status}",
                          details={"commandId": command_id, "actor": command.actor,
                                   "state": acknowledgement.state.model_dump(by_alias=True),
                                   "reason": acknowledgement.reason}))
    if acknowledgement.accepted:
        # Only a command the device actually carried out says something about what the user wants.
        automation.record_user_command(store, command)
    return automation.run(store)


# ---- requests from people ---------------------------------------------------------------------------------
def request_command(store: Storage, device_id: str, name: str, level: int | None, username: str,
                    may_clear_fault: bool) -> CommandRecord:
    device = store.get_device(device_id)
    if device is None:
        raise UnknownDevice("unknown device")
    # A sensor has nothing to switch, with one exception: "off" is how a person releases a device from a fault
    # lockout, and the boot guard can lock a sensor out like any other device.
    releases_lockout = name == "off" and device.state.mode == "fault_lockout"
    if device.kind.value == "sensor" and not releases_lockout:
        raise UnsupportedCommand("sensor devices are read-only")
    if not device.online:
        # Queueing a wish for a device nobody can reach is how stale commands are born.
        raise DeviceOffline("the device is offline; try again when it is back")
    if name == "setLevel" and device.kind.value != "fan":
        raise UnsupportedCommand("setLevel is supported only by fan devices")
    if name == "setLevel" and level is None:
        raise UnsupportedCommand("setLevel requires level")
    if device.state.mode == "fault_lockout" and name == "off" and not may_clear_fault:
        raise NotAllowed("clearing a fault lockout needs the fault.reset permission")

    record = CommandRecord(device_id=device_id, command=name, level=level, actor="user", requested_by=username)
    store.add_command(record)
    store.add_event(Event(type="command_requested", device_id=device_id, message=f"{record.command} requested",
                          details={"commandId": record.id, "actor": "user", "requestedBy": username,
                                   "level": record.level}))
    return record


# ---- the passing of time ----------------------------------------------------------------------------------
def evaluate_automations(store: Storage) -> list[CommandRecord]:
    return automation.run(store)


def expire_commands(store: Storage) -> list[CommandRecord]:
    expired = store.expire_commands(int(clock.now().timestamp() * 1000))
    for command in expired:
        store.on_change({"type": "command_status", "commandId": command.id, "deviceId": command.device_id,
                         "command": command.command, "level": command.level, "actor": command.actor,
                         "status": "timed_out", "reason": "no answer from the device"})
        store.add_event(Event(type="command_timed_out", severity="warning", device_id=command.device_id,
                              message=f"Command {command.command} cancelled: the device did not answer in time",
                              details={"commandId": command.id, "actor": command.actor}))
    return expired


def purge_old_telemetry(store: Storage) -> int:
    """Raw reports are for the live chart; what happened to the home is in the audit trail, which is kept."""
    return store.delete_telemetry_before(int((clock.now() - TELEMETRY_KEPT_FOR).timestamp() * 1000))


def scan_offline_devices(store: Storage, seconds: int = 120) -> list[str]:
    cutoff = clock.now() - timedelta(seconds=seconds)
    offline = store.mark_offline_devices(cutoff.isoformat())
    for device_id in offline:
        store.add_event(Event(type="device_offline", severity="warning", device_id=device_id,
                              message="No telemetry received within offline threshold", details={"seconds": seconds}))
    return offline
