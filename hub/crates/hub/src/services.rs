//! Use cases: one function per thing the hub does when something arrives or time passes. No HTTP and no MQTT here.
use chrono::TimeDelta;
use serde::Deserialize;
use serde_json::json;

use crate::automation::{self, Hub};
use crate::clock;
use crate::error::{Error, Result};
use crate::model::{Command, CommandName, CommandStatus, DeviceKind, DeviceState, Event, FAN, SENSOR, Severity};
use crate::store::{Origin, PURGE_BATCH, Report};

/// Outside this the number is nonsense. It is deliberately wider than any safe temperature: a device that overheats must
/// still be heard, because the same report carries its fault lockout.
const PLAUSIBLE_TEMPERATURE_C: std::ops::RangeInclusive<f64> = -40.0..=150.0;
const PLAUSIBLE_POWER_W: f64 = 3_500.0;
const RESTART_ALERT_COUNT: i64 = 3;
const RESTART_ALERT_WINDOW: TimeDelta = TimeDelta::minutes(10);
const REPORTS_KEPT_FOR: TimeDelta = TimeDelta::days(7);
/// 2020-01-01: no device of this system has really lived earlier.
const CLOCK_NOT_SET_BEFORE_MS: i64 = 1_577_836_800_000;
const DAY_MS: i64 = 86_400_000;

// ---- reports from devices --------------------------------------------------------------------------------------------
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Telemetry {
    pub device_id: String,
    /// Counts the device's boots. A restart begins a new sequence, so (device, boot, sequence) stays unique.
    #[serde(default)]
    pub boot_id: i64,
    pub sequence: i64,
    pub timestamp_ms: i64,
    pub capability: String,
    pub state: DeviceState,
}

impl Telemetry {
    /// The time to file this report under.
    fn checked_timestamp(&self) -> Result<i64> {
        let now_ms = chrono::Utc::now().timestamp_millis();
        match self.timestamp_ms {
            ..0 => Err(Error::InvalidMessage("timestamp is negative".into())),
            // A microcontroller before its first NTP answer counts from 1970: use the time of arrival.
            0..CLOCK_NOT_SET_BEFORE_MS => Ok(now_ms),
            old if old < now_ms - DAY_MS => Err(Error::InvalidMessage("timestamp is older than 24 hours".into())),
            sent => Ok(sent),
        }
    }

    fn check(&self) -> Result<()> {
        if self.capability != "deviceState" || self.sequence < 1 || self.boot_id < 0 {
            return Err(Error::InvalidMessage("capability, sequence or bootId is not valid".into()));
        }
        self.state.check()?;
        if self.state.temperature_c.is_some_and(|t| !PLAUSIBLE_TEMPERATURE_C.contains(&t)) {
            return Err(Error::InvalidReading("temperature out of supported range"));
        }
        if self.state.humidity_pct.is_some_and(|h| !(0.0..=100.0).contains(&h)) {
            return Err(Error::InvalidReading("humidity out of supported range"));
        }
        if self.state.power_w > PLAUSIBLE_POWER_W {
            return Err(Error::InvalidReading("power exceeds demo safety boundary"));
        }
        Ok(())
    }
}

pub fn ingest_telemetry(hub: &Hub, telemetry: &Telemetry) -> Result<()> {
    telemetry.check()?;
    let timestamp_ms = telemetry.checked_timestamp()?;
    let Telemetry { device_id, boot_id, sequence, state, .. } = telemetry;
    if hub.store.device(device_id)?.is_none() {
        return Err(Error::UnknownDevice);
    }
    if hub.live().simulated_sensor == Some(device_id) {
        return Ok(()); // a demo scenario is playing the sensor's part; the real reading is set aside meanwhile
    }
    // Not written to the audit trail: one row every two seconds per device buries the alerts people need to read.
    let report = Report { device_id, boot_id: *boot_id, sequence: *sequence, timestamp_ms, state };
    if hub.store.save_report(&report, Origin::Device)? {
        device_restarted(hub, device_id, *boot_id)?;
    }
    Ok(())
}

fn device_restarted(hub: &Hub, device_id: &str, boot_id: i64) -> Result<()> {
    let window_start = clock::now() - RESTART_ALERT_WINDOW;
    let restarts = hub.store.count_events_since("device_restarted", device_id, window_start)? + 1;
    let event = if restarts >= RESTART_ALERT_COUNT {
        let minutes = RESTART_ALERT_WINDOW.num_minutes();
        Event::new("device_restarted", format!("Restarted {restarts} times in {minutes} minutes: it needs attention"))
            .severity(Severity::Critical)
    } else {
        Event::new("device_restarted", "Restarted (power or a crash). It came back switched off.")
            .severity(Severity::Warning)
    };
    let details = json!({ "bootId": boot_id, "restartsInWindow": restarts });
    hub.store.add_event(&event.device(device_id).details(details))?;
    if device_id == SENSOR || device_id == FAN {
        // Power came back: nothing is assumed about who is home. Start again from the sensor.
        automation::reset_home(hub)?;
        let message = "After the restart the home is treated as empty until the sensor says otherwise";
        hub.store.add_event(&Event::new("home_state_reset", message).device(device_id))?;
    }
    Ok(())
}

pub fn device_connection_changed(hub: &Hub, device_id: &str, online: bool) -> Result<()> {
    if hub.store.device(device_id)?.is_none() {
        return Err(Error::UnknownDevice);
    }
    if hub.store.set_online(device_id, online)? {
        let event = if online {
            Event::new("device_online", "Connected again")
        } else {
            Event::new("device_offline", "Lost its connection (reported by the broker)").severity(Severity::Warning)
        };
        hub.store.add_event(&event.device(device_id))?;
    }
    Ok(())
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Answer {
    pub command_id: String,
    pub accepted: bool,
    pub state: DeviceState,
    pub reason: Option<String>,
}

/// Records a device's answer. `from_device` is who actually sent it, taken from the MQTT topic.
pub fn acknowledge_command(hub: &Hub, answer: &Answer, from_device: &str) -> Result<Vec<Command>> {
    answer.state.check()?;
    if answer.reason.as_ref().is_some_and(|reason| reason.chars().count() > 160) {
        return Err(Error::InvalidMessage("reason is longer than 160 characters".into()));
    }
    let store = &hub.store;
    let command = store.command(&answer.command_id)?.ok_or(Error::UnknownCommand)?;
    if command.device_id != from_device {
        let message = "A device tried to answer a command that was sent to a different device";
        store.add_event(
            &Event::new("security_ack_wrong_device", message)
                .severity(Severity::Critical)
                .device(from_device)
                .details(json!({ "commandId": command.id, "claimedBy": from_device, "belongsTo": command.device_id })),
        )?;
        return Err(Error::AnswerFromWrongDevice);
    }
    let status = if answer.accepted { CommandStatus::Acknowledged } else { CommandStatus::Rejected };
    if !store.resolve_command(&command.id, status)? {
        return Err(Error::CommandNotPending);
    }
    announce_status(hub, &command, status, answer.reason.as_deref());
    if answer.accepted {
        store.save_device_state(&command.device_id, &answer.state)?;
    }
    let (kind, severity) = if answer.accepted {
        ("command_acknowledged", Severity::Info)
    } else {
        ("command_rejected", Severity::Warning)
    };
    store.add_event(
        &Event::new(kind, format!("Command {} {}", command.command.as_str(), status.as_str()))
            .severity(severity)
            .device(&command.device_id)
            .details(json!({ "commandId": command.id, "actor": command.actor, "state": answer.state,
                             "reason": answer.reason })),
    )?;
    if answer.accepted {
        // Only a command the device actually carried out says something about what the user wants.
        automation::record_user_command(hub, &command)?;
    }
    automation::run(hub)
}

fn announce_status(hub: &Hub, command: &Command, status: CommandStatus, reason: Option<&str>) {
    hub.store.announce(json!({
        "type": "command_status", "commandId": command.id, "deviceId": command.device_id, "command": command.command,
        "level": command.level, "actor": command.actor, "status": status, "reason": reason,
    }));
}

// ---- requests from people --------------------------------------------------------------------------------------------
pub fn request_command(
    hub: &Hub,
    device_id: &str,
    name: CommandName,
    level: Option<u8>,
    username: &str,
    may_clear_fault: bool,
) -> Result<Command> {
    let device = hub.store.device(device_id)?.ok_or(Error::UnknownDevice)?;
    // A sensor has nothing to switch, with one exception: "off" is how a person releases a device from a fault lockout,
    // and the boot guard can lock a sensor out like any other device.
    let releases_lockout = name == CommandName::Off && device.state.locked_out();
    if device.kind == DeviceKind::Sensor && !releases_lockout {
        return Err(Error::Unsupported("sensor devices are read-only"));
    }
    if !device.online {
        return Err(Error::DeviceOffline); // queueing a wish for a device nobody can reach is how stale commands are born
    }
    if name == CommandName::SetLevel && device.kind != DeviceKind::Fan {
        return Err(Error::Unsupported("setLevel is supported only by fan devices"));
    }
    if name == CommandName::SetLevel && level.is_none() {
        return Err(Error::Unsupported("setLevel requires level"));
    }
    if releases_lockout && !may_clear_fault {
        return Err(Error::NotAllowed("clearing a fault lockout needs the fault.reset permission".into()));
    }
    let command = Command::from_user(device_id, name, level, username);
    hub.store.add_command(&command)?;
    let details = json!({ "commandId": command.id, "actor": "user", "requestedBy": username, "level": level });
    let message = format!("{} requested", name.as_str());
    hub.store.add_event(&Event::new("command_requested", message).device(device_id).details(details))?;
    Ok(command)
}

// ---- the passing of time ---------------------------------------------------------------------------------------------
pub fn expire_commands(hub: &Hub) -> Result<()> {
    for command in hub.store.expire_commands(clock::now())? {
        announce_status(hub, &command, CommandStatus::TimedOut, Some("no answer from the device"));
        let message = format!("Command {} cancelled: the device did not answer in time", command.command.as_str());
        hub.store.add_event(
            &Event::new("command_timed_out", message)
                .severity(Severity::Warning)
                .device(&command.device_id)
                .details(json!({ "commandId": command.id, "actor": command.actor })),
        )?;
    }
    Ok(())
}

/// Raw reports are for the live chart; what happened to the home is in the audit trail, which is kept.
pub fn purge_old_reports(hub: &Hub) -> Result<usize> {
    purge_old_reports_in_batches(hub, PURGE_BATCH)
}

pub fn purge_old_reports_in_batches(hub: &Hub, batch: usize) -> Result<usize> {
    hub.store.delete_reports_before((clock::now() - REPORTS_KEPT_FOR).timestamp_millis(), batch)
}

pub fn scan_offline_devices(hub: &Hub, seconds: i64) -> Result<Vec<String>> {
    let offline = hub.store.mark_silent_offline(clock::now() - TimeDelta::seconds(seconds))?;
    for device_id in &offline {
        hub.store.add_event(
            &Event::new("device_offline", "No telemetry received within offline threshold")
                .severity(Severity::Warning)
                .device(device_id)
                .details(json!({ "seconds": seconds })),
        )?;
    }
    Ok(offline)
}
