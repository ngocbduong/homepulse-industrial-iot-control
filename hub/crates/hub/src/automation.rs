//! Runs the automation rules against the stored state.
//!
//! The rules themselves are pure and live in the `homepulse-rules` crate. This module is the part with side effects: it
//! reads what the devices last reported, advances the home state, records what happened, and queues a command.
use std::sync::{Mutex, MutexGuard, PoisonError};

use chrono::TimeDelta;
use homepulse_rules::{
    self as rules, COOL_TEMPERATURE_C, Decision, FanContext, HOT_TEMPERATURE_C, HomeState, Override, Reason, Timing,
};
use serde_json::{Value, json};

use crate::clock::{self, Time, seconds_between};
use crate::error::Result;
use crate::model::{Actor, BACKUP_SENSOR, Command, Device, Event, FAN, SENSOR, Severity};
use crate::store::{Home, Store};

pub struct Hub {
    pub store: Store,
    /// The durations as configured. A demo compresses the copy in `Live`; the rules themselves do not change.
    pub real_timing: Timing,
    live: Mutex<Live>,
    /// Device reports, the timer and the demo may all call `run` at once.
    running: Mutex<()>,
}

pub struct Live {
    pub timing: Timing,
    /// Commands created before this moment do not start a hold (set by the demo).
    pub hold_epoch: Option<Time>,
    /// Sensor a demo scenario is playing; reports from the real one are set aside.
    pub simulated_sensor: Option<&'static str>,
    pub source: Source,
}

/// Where automation last took its room reading from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Source {
    /// The hub has only just started and the main sensor has not reported in yet: no baseline to compare with.
    NotYetKnown,
    Nowhere,
    Device(&'static str),
}

impl Source {
    pub fn device_id(self) -> Option<&'static str> {
        if let Self::Device(id) = self { Some(id) } else { None }
    }
}

pub struct RoomReading {
    pub temperature_c: Option<f64>,
    /// `None`: nobody can tell, there is no working presence sensor.
    pub present: Option<bool>,
    pub source: Source,
}

impl Hub {
    pub fn new(store: Store, timing: Timing) -> Self {
        let live = Live { timing, hold_epoch: None, simulated_sensor: None, source: Source::NotYetKnown };
        Self { store, real_timing: timing, live: Mutex::new(live), running: Mutex::new(()) }
    }

    /// Never hold this while calling anything else: it guards a few plain values, nothing more.
    pub fn live(&self) -> MutexGuard<'_, Live> {
        self.live.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn timing(&self) -> Timing {
        self.live().timing
    }
}

pub fn reset_home(hub: &Hub) -> Result<()> {
    hub.store.clear_overrides()?;
    hub.store.set_home(&Home { state: HomeState::Away, since: None, last_presence: None }, true)
}

// ---- where the room reading comes from -------------------------------------------------------------------------------
/// Temperature: main sensor, else the backup sensor, else what the fan measures itself.
///
/// A sensor can be online and still have no temperature (null: its measuring part failed), so each step asks for a value,
/// not just for a sign of life. Presence comes from the first room sensor that reports at all. Without one it is `None`:
/// "we cannot tell whether someone is home" is a different fact from "nobody is home", and the caller must not treat it
/// as an empty house.
pub fn read_room(hub: &Hub, now: Time) -> Result<RoomReading> {
    let oldest_s = hub.timing().stale_after_s;
    let fresh = |id: &'static str| -> Result<Option<(&'static str, Device)>> {
        Ok(hub
            .store
            .device(id)?
            .filter(|device| device.online && device.last_seen.is_some_and(|at| seconds_between(at, now) <= oldest_s))
            .map(|device| (id, device)))
    };
    let (main, backup, fan) = (fresh(SENSOR)?, fresh(BACKUP_SENSOR)?, fresh(FAN)?);
    let present = main.as_ref().or(backup.as_ref()).map(|(_, sensor)| sensor.state.level > 0);
    let heard_first = main.as_ref().or(backup.as_ref()).map_or(Source::Nowhere, |(id, _)| Source::Device(id));
    let measured = [main, backup, fan]
        .into_iter()
        .flatten()
        .find_map(|(id, device)| device.state.temperature_c.map(|temperature| (id, temperature)));
    Ok(match measured {
        Some((id, temperature)) => {
            RoomReading { temperature_c: Some(temperature), present, source: Source::Device(id) }
        }
        None => RoomReading { temperature_c: None, present, source: heard_first },
    })
}

fn note_source(hub: &Hub, source: Source) -> Result<()> {
    let previous = {
        let mut live = hub.live();
        if live.source == Source::NotYetKnown && source != Source::Device(SENSOR) {
            return Ok(());
        }
        std::mem::replace(&mut live.source, source)
    };
    if previous == source || previous == Source::NotYetKnown {
        return Ok(());
    }
    let (severity, message) = match source.device_id() {
        Some(SENSOR) => (Severity::Info, "Main sensor is measuring again"),
        Some(BACKUP_SENSOR) => (Severity::Warning, "Main sensor gives no temperature: using the backup sensor"),
        Some(_) => (
            Severity::Warning,
            "No room sensor gives a temperature: using the fan's own. If presence is unknown too, the home state is \
             frozen",
        ),
        None => (Severity::Critical, "No temperature source at all: automation leaves every device as it is"),
    };
    hub.store.add_event(
        &Event::new("sensing_source_changed", message)
            .severity(severity)
            .device(source.device_id().unwrap_or(SENSOR))
            .details(json!({ "from": previous.device_id(), "to": source.device_id() })),
    )
}

// ---- the two things automation does ----------------------------------------------------------------------------------
fn advance_home(hub: &Hub, present: bool, now: Time) -> Result<HomeState> {
    let Home { state, since, last_presence } = hub.store.home()?;
    let last_presence = if present { Some(now) } else { last_presence };
    let in_state_s = since.map_or(0.0, |at| seconds_between(at, now));
    let since_presence_s = last_presence.map(|at| seconds_between(at, now));
    let next = rules::next_home_state(&hub.timing(), state, in_state_s, since_presence_s);
    let changed = next != state;
    if changed {
        if next == HomeState::Away {
            hub.store.clear_overrides()?;
        }
        let message = match (state, next) {
            (_, HomeState::Arriving) => "Someone arrived. Automation waits to see whether they stay.",
            (_, HomeState::Home) => "Someone is staying. Temperature automation is active.",
            (HomeState::Arriving, _) => "They left again. Nothing was switched on.",
            _ => "Everyone left. Manual choices were cleared and automation is in charge again.",
        };
        let details = json!({ "from": state.as_str(), "to": next.as_str() });
        hub.store.add_event(&Event::new("home_state_changed", message).details(details))?;
    }
    let since = if changed { Some(now) } else { since };
    hub.store.set_home(&Home { state: next, since, last_presence }, changed)?;
    Ok(next)
}

/// The fan was switched on by hand while nobody was home, and nobody came: automation takes it back.
fn end_unattended_run(hub: &Hub, now: Time) -> Result<()> {
    if hub.store.override_of(FAN)? != Some(Override::Engaged) {
        return Ok(());
    }
    let Some(last_sign_of_a_person) = hub.store.last_user_command_time(FAN)?.max(hub.store.home()?.last_presence)
    else {
        return Ok(());
    };
    let unattended_s = seconds_between(last_sign_of_a_person, now);
    if unattended_s >= hub.timing().unattended_s {
        hub.store.clear_override(FAN)?;
        hub.store.add_event(
            &Event::new(
                "automation_override",
                "Switched on by hand, but nobody came home: automation is in charge again",
            )
            .device(FAN)
            .details(json!({ "mode": null, "secondsUnattended": unattended_s.round() })),
        )?;
    }
    Ok(())
}

/// Advances the home state and applies the fan rule. Called on every device report and on a timer.
pub fn run(hub: &Hub) -> Result<Vec<Command>> {
    let _one_at_a_time = hub.running.lock().unwrap_or_else(PoisonError::into_inner);
    let store = &hub.store;
    let (Some(sensor), Some(fan)) = (store.device(SENSOR)?, store.device(FAN)?) else { return Ok(vec![]) };
    let now = clock::now();
    let reading = read_room(hub, now)?;
    note_source(hub, reading.source)?;
    let home = match reading.present {
        None => store.home()?.state, // cannot tell who is home: keep what we believed, change nothing
        Some(present) => advance_home(hub, present, now)?,
    };
    if home == HomeState::Away && reading.present.is_some() {
        end_unattended_run(hub, now)?;
    }

    let (timing, hold_epoch) = {
        let live = hub.live();
        (live.timing, live.hold_epoch)
    };
    let last_command = store.last_command_time(FAN)?.filter(|at| hold_epoch.is_none_or(|epoch| *at >= epoch));
    let context = FanContext {
        home,
        manual: store.override_of(FAN)?,
        fan_available: fan.online && !fan.state.locked_out(),
        fan_level: fan.state.running_level(),
        has_pending_command: store.has_pending_command(FAN)?,
        hold_remaining_s: last_command.map_or(0.0, |at| timing.min_hold_s - seconds_between(at, now)),
        temperature_c: reading.temperature_c,
    };
    let (level, reason) = match rules::desired_fan_level(&context) {
        Decision::Set(level, reason) => (level, reason),
        Decision::Leave(Reason::StaleReading) => {
            report_paused(hub, &sensor, now)?;
            return Ok(vec![]);
        }
        Decision::Leave(_) => return Ok(vec![]),
    };
    let message = match reason {
        Reason::Hot => "Room is hot: fan raised to speed 2",
        Reason::CooledDown => "Room has cooled down: fan reduced to speed 1",
        _ => "Nobody home: fan adjusted to save energy",
    };
    let command = Command::from_automation(FAN, level, reason.as_str());
    store.add_command(&command)?;
    store.add_event(&Event::new("automation_triggered", message).device(FAN).details(json!({
        "commandId": command.id, "reason": reason.as_str(), "level": level, "home": home.as_str(),
        "temperatureC": context.temperature_c, "previousLevel": context.fan_level,
    })))?;
    Ok(vec![command])
}

/// Said once every ten minutes, not on every pass.
fn report_paused(hub: &Hub, sensor: &Device, now: Time) -> Result<()> {
    if hub.store.count_events_since("automation_paused", SENSOR, now - TimeDelta::minutes(10))? > 0 {
        return Ok(());
    }
    hub.store.add_event(
        &Event::new("automation_paused", "Temperature automation paused: no recent reading from the sensor")
            .severity(Severity::Warning)
            .device(SENSOR)
            .details(json!({ "readingAgeSeconds": sensor.last_seen.map(|at| seconds_between(at, now)) })),
    )
}

/// A device confirmed something the user asked for by hand: remember what that says about their wishes.
pub fn record_user_command(hub: &Hub, command: &Command) -> Result<()> {
    if command.actor != Actor::User || command.device_id != FAN {
        return Ok(());
    }
    let mode = rules::override_for(command.command.as_str(), command.level);
    if hub.store.override_of(FAN)? == Some(mode) {
        return Ok(());
    }
    hub.store.set_override(FAN, mode, command.requested_by.as_deref())?;
    let message = match mode {
        Override::Suspended => "Automation paused for this device until everyone leaves: it was switched off by hand",
        Override::Engaged => "Switched on by hand: automation will now adjust it by temperature",
    };
    let details = json!({ "mode": mode.as_str(), "by": command.requested_by });
    hub.store.add_event(&Event::new("automation_override", message).device(FAN).details(details))
}

/// Human-readable rules, generated from the real values so that the UI cannot drift from the behaviour.
pub fn describe(timing: &Timing, offline_after_s: i64) -> Value {
    let minutes = |seconds: f64| format!("{} min", seconds / 60.0);
    let rule = |id: &str, trigger: String, action: String| json!({ "id": id, "trigger": trigger, "action": action });
    json!([
        rule(
            "HOME",
            format!("Motion sensed, then still present after {}", minutes(timing.dwell_s)),
            "Home is occupied: temperature automation starts".into(),
        ),
        rule("AUTO-01", format!("Occupied and {HOT_TEMPERATURE_C} °C or warmer"), "Fan to at least speed 2".into()),
        rule(
            "AUTO-02",
            format!("{COOL_TEMPERATURE_C} °C or cooler"),
            "Fan reduced to speed 1 (not switched off)".into(),
        ),
        rule(
            "AUTO-04",
            "You switch the fan off by hand".into(),
            "Automation leaves it alone until everyone has left".into(),
        ),
        rule(
            "AUTO-05",
            format!("No motion for {}", minutes(timing.away_after_s)),
            "Home is empty: fan off, manual choices cleared".into(),
        ),
        rule(
            "AUTO-06",
            format!(
                "You switch the fan on while nobody is home, and nobody comes for {}",
                minutes(timing.unattended_s)
            ),
            "Automation takes over: fan off".into(),
        ),
        rule(
            "HOLD",
            "Any command to the fan".into(),
            format!("No automatic change for {}", minutes(timing.min_hold_s)),
        ),
        rule(
            "AUTO-03",
            format!("No telemetry from a device for {offline_after_s} s"),
            "Mark it offline and raise an alert".into(),
        ),
    ])
}
