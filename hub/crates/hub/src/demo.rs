//! Click-to-run demo scenarios.
//!
//! What is simulated and what is real:
//! - Simulated: the room. While a scenario runs, the hub replaces the sensor's readings with a small thermal model (the
//!   room warms up on its own and cools according to the fan's speed) and a scripted person.
//! - Real: everything else. `automation::run` makes the decisions, commands travel to the fan runtime the usual way, and
//!   the model reads the speed the fan actually reports.
//! - Time is compressed: automation durations are divided by `TIME_SCALE` (5 min of dwell = 10 s on screen). The clock
//!   itself is untouched, so audit timestamps stay true.
use std::ops::Range;
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::sync::{Arc, Mutex, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use axum::http::StatusCode;
use serde_json::{Value, json};

use crate::automation::{self, Hub};
use crate::clock;
use crate::error::{Error, Result};
use crate::model::{Command, CommandName, DeviceState, Event, FAN, SENSOR, Severity};
use crate::mqtt::Link;
use crate::services;
use crate::store::{Origin, Report};

pub const TIME_SCALE: f64 = 30.0;
const TICK_S: f64 = 1.0;
const START_TEMPERATURE_C: f64 = 29.6;
/// Temperature the room drifts towards for each fan speed, and how fast (fraction of the gap closed per tick).
const EQUILIBRIUM_C: [f64; 4] = [31.0, 28.0, 25.5, 24.5];
const DRIFT_PER_TICK: f64 = 0.10;

pub struct Scenario {
    pub id: &'static str,
    title: &'static str,
    summary: &'static str,
    duration_s: f64,
    /// Seconds during which someone is in the room.
    presence: &'static [Range<f64>],
    /// What is being done TO the system; its reactions come from the audit trail.
    notes: &'static [(f64, &'static str)],
    user_off_at_s: Option<f64>,
}

const SCENARIOS: [Scenario; 4] = [
    Scenario {
        id: "stay",
        title: "Comes home and stays",
        summary: "Someone walks in and stays. After the 5-minute dwell the fan starts, then slows down once the room has \
                  cooled.",
        duration_s: 42.0,
        presence: &[3.0..42.0],
        notes: &[
            (0.0, "The room is warm and empty."),
            (3.0, "Someone walks in."),
            (13.0, "They are still here after 5 minutes."),
            (24.0, "The room is cooling down."),
        ],
        user_off_at_s: None,
    },
    Scenario {
        id: "leave_again",
        title: "Comes in, leaves after 2 minutes",
        summary: "Someone walks in and leaves again 2 minutes later. Nothing should be switched on.",
        duration_s: 20.0,
        presence: &[3.0..7.0],
        notes: &[
            (0.0, "The room is warm and empty."),
            (3.0, "Someone walks in."),
            (7.0, "They leave again after 2 minutes."),
            (12.0, "Nobody came back."),
        ],
        user_off_at_s: None,
    },
    Scenario {
        id: "manual_off",
        title: "Switches the fan off by hand",
        summary: "The fan starts automatically, the person switches it off, and automation must leave it alone until they \
                  have left.",
        duration_s: 76.0,
        presence: &[3.0..34.0, 57.0..76.0],
        notes: &[
            (0.0, "The room is warm and empty."),
            (3.0, "Someone walks in and stays."),
            (22.0, "They switch the fan off by hand."),
            (24.0, "The room warms up again. The fan must stay off."),
            (34.0, "They leave home."),
            (57.0, "They come back and stay."),
            (67.0, "A new visit: automation is in charge again."),
        ],
        user_off_at_s: Some(22.0),
    },
    Scenario {
        id: "everyone_leaves",
        title: "Everyone leaves",
        summary: "The fan is running for someone at home. They leave, and the empty home should stop spending power.",
        duration_s: 54.0,
        presence: &[3.0..24.0],
        notes: &[
            (0.0, "The room is warm and empty."),
            (3.0, "Someone walks in and stays."),
            (24.0, "They leave home."),
            (44.0, "10 minutes without anyone."),
        ],
        user_off_at_s: None,
    },
];

/// Real failures on request, as (id, title, summary). Each one is a message to the device simulator (or, for the hub, a
/// real crash); what happens next is the system's own reaction, not a script.
const FAULTS: [(&str, &str, &str); 5] = [
    (
        "fan_power_cut",
        "Fan loses power",
        "The fan process is killed. It restarts switched off, with a new boot number.",
    ),
    (
        "fan_network_loss",
        "Fan loses its network (25 s)",
        "The broker announces it offline; the hub refuses new commands for it.",
    ),
    ("sensor_failure", "Main sensor fails (45 s)", "Automation should carry on with the backup sensor."),
    ("fan_crash_loop", "Fan keeps crashing", "Five restarts in a row. The fan must stop trying and lock itself out."),
    ("hub_crash", "Hub crashes", "The hub process dies and is restarted. Devices keep their state meanwhile."),
];

pub fn inject_fault(kind: &str, link: &Arc<Link>) -> Result<()> {
    let reboot = json!({ "action": "reboot" });
    let delivered = match kind {
        "hub_crash" => {
            std::thread::spawn(|| {
                std::thread::sleep(Duration::from_millis(500)); // after the HTTP answer has left
                std::process::exit(1); // no clean-up, like a real crash
            });
            true
        }
        "fan_power_cut" => link.send_to_simulator(FAN, &reboot),
        "fan_network_loss" => link.send_to_simulator(FAN, &json!({ "action": "silence", "seconds": 25 })),
        "sensor_failure" => link.send_to_simulator(SENSOR, &json!({ "action": "silence", "seconds": 45 })),
        "fan_crash_loop" => {
            let first = link.send_to_simulator(FAN, &reboot);
            let link = link.clone();
            std::thread::spawn(move || {
                for _ in 1..5 {
                    std::thread::sleep(Duration::from_secs(4)); // long enough for the fan to come back and listen again
                    link.send_to_simulator(FAN, &reboot);
                }
            });
            first
        }
        _ => return Err(Error::Http(StatusCode::NOT_FOUND, "unknown fault")),
    };
    if delivered {
        return Ok(());
    }
    let detail = "the hub is not connected to a broker, so it cannot reach the device simulators";
    Err(Error::Http(StatusCode::SERVICE_UNAVAILABLE, detail))
}

struct Running {
    /// Dropping this ends the scenario: the other end sees the channel close.
    _stop: Sender<()>,
    thread: JoinHandle<()>,
}

pub struct Runner {
    hub: Arc<Hub>,
    current: Mutex<Option<Running>>,
    status: Arc<Mutex<Value>>,
}

impl Runner {
    pub fn new(hub: Arc<Hub>) -> Self {
        Self {
            hub,
            current: Mutex::new(None),
            status: Arc::new(Mutex::new(json!({ "type": "demo", "running": false }))),
        }
    }

    pub fn catalogue(&self) -> Value {
        let scenarios = SCENARIOS
            .map(|s| json!({ "id": s.id, "title": s.title, "summary": s.summary, "durationSeconds": s.duration_s }));
        let faults = FAULTS.map(|(id, title, summary)| json!({ "id": id, "title": title, "summary": summary }));
        let status = self.status.lock().unwrap_or_else(PoisonError::into_inner).clone();
        json!({ "scenarios": scenarios, "status": status, "timeScale": TIME_SCALE, "faults": faults })
    }

    /// `speed` is above 1 only in tests, to replay a scenario faster than the screen needs.
    pub fn start(&self, scenario_id: &str, username: &str, speed: f64) -> Result<Value> {
        let scenario = SCENARIOS
            .into_iter()
            .find(|scenario| scenario.id == scenario_id)
            .ok_or(Error::Http(StatusCode::NOT_FOUND, "unknown scenario"))?;
        let mut current = self.current.lock().unwrap_or_else(PoisonError::into_inner);
        halt(current.take());
        let (stop, stopped) = channel();
        let show = Show { hub: self.hub.clone(), status: self.status.clone(), scenario, stopped, speed };
        let username = username.to_owned();
        let thread = std::thread::Builder::new().name("demo".into()).spawn(move || show.run(&username));
        let thread = thread.map_err(|error| Error::Internal(format!("demo thread: {error}")))?;
        *current = Some(Running { _stop: stop, thread });
        Ok(json!({ "started": scenario_id }))
    }

    pub fn stop(&self) {
        halt(self.current.lock().unwrap_or_else(PoisonError::into_inner).take());
    }

    #[cfg(feature = "testkit")]
    pub fn is_running(&self) -> bool {
        let current = self.current.lock().unwrap_or_else(PoisonError::into_inner);
        current.as_ref().is_some_and(|running| !running.thread.is_finished())
    }
}

fn halt(running: Option<Running>) {
    if let Some(Running { _stop: stop, thread }) = running {
        drop(stop);
        if thread.join().is_err() {
            println!("[demo] the scenario thread had panicked");
        }
    }
}

struct Show {
    hub: Arc<Hub>,
    status: Arc<Mutex<Value>>,
    scenario: Scenario,
    stopped: Receiver<()>,
    speed: f64,
}

impl Show {
    fn run(self, username: &str) {
        let mut temperature = START_TEMPERATURE_C;
        {
            let mut live = self.hub.live();
            live.simulated_sensor = Some(SENSOR);
            live.timing = self.hub.real_timing.compressed(TIME_SCALE * self.speed);
        }
        if let Err(error) = self.play(username, &mut temperature) {
            println!("[demo] stopped early: {error}");
        }
        // Whatever happened above, the live system gets its sensor and its real durations back.
        {
            let mut live = self.hub.live();
            live.timing = self.hub.real_timing;
            live.hold_epoch = None;
        }
        if let Err(error) = automation::reset_home(&self.hub) {
            println!("[demo] could not reset the home state: {error}");
        }
        self.hub.live().simulated_sensor = None;
        self.report(self.scenario.duration_s, temperature, false, None, false);
    }

    fn play(&self, username: &str, temperature: &mut f64) -> Result<()> {
        let store = &self.hub.store;
        let tick = Duration::from_secs_f64(TICK_S / self.speed);
        self.reset_room(tick / 4)?;
        self.hub.live().hold_epoch = Some(clock::now()); // commands from before the scenario do not start a hold
        let started = Instant::now();
        let mut user_off_at_s = self.scenario.user_off_at_s;
        loop {
            let elapsed = started.elapsed().as_secs_f64() * self.speed;
            if elapsed >= self.scenario.duration_s {
                return Ok(());
            }
            let present = self.scenario.presence.iter().any(|interval| interval.contains(&elapsed));
            let fan_level = store.device(FAN)?.map_or(0, |fan| fan.state.running_level());
            *temperature += (EQUILIBRIUM_C[usize::from(fan_level.min(3))] - *temperature) * DRIFT_PER_TICK;
            let state = DeviceState {
                on: true,
                level: u8::from(present),
                temperature_c: Some(two_decimals(*temperature)),
                humidity_pct: Some(62.0),
                ..DeviceState::default()
            };
            let now = chrono::Utc::now();
            let report = Report {
                device_id: SENSOR,
                boot_id: store.device(SENSOR)?.map_or(0, |sensor| sensor.boot_id), // same boot: not a restart
                sequence: now.timestamp_micros(),
                timestamp_ms: now.timestamp_millis(),
                state: &state,
            };
            store.save_report(&report, Origin::Demo)?;
            if user_off_at_s.is_some_and(|at| elapsed >= at) {
                user_off_at_s = None;
                self.user_switches_fan_off(username)?;
            }
            automation::run(&self.hub)?;
            self.report(elapsed, *temperature, present, Some(fan_level), true);
            if !self.wait(tick) {
                return Ok(());
            }
        }
    }

    /// Returns false when the scenario was stopped.
    fn wait(&self, duration: Duration) -> bool {
        self.stopped.recv_timeout(duration) == Err(RecvTimeoutError::Timeout)
    }

    /// Every scenario starts from the same picture: fan off, nobody home, no manual choices.
    fn reset_room(&self, pause: Duration) -> Result<()> {
        let store = &self.hub.store;
        if store.device(FAN)?.is_some_and(|fan| fan.online && fan.state.on && !fan.state.locked_out()) {
            store.add_command(&Command::from_automation(FAN, 0, "demo_reset"))?;
            let deadline = Instant::now() + Duration::from_secs(4);
            while store.has_pending_command(FAN)? && Instant::now() < deadline && self.wait(pause) {}
        }
        automation::reset_home(&self.hub)
    }

    /// Through the same checks as a real button press. "off" also releases a fault lockout, and a demo must never do
    /// that, whoever started it.
    fn user_switches_fan_off(&self, username: &str) -> Result<()> {
        let username = format!("{username} (demo)");
        match services::request_command(&self.hub, FAN, CommandName::Off, None, &username, false) {
            Ok(_) => Ok(()),
            Err(Error::Internal(error)) => Err(Error::Internal(error)),
            Err(refusal) => self.hub.store.add_event(
                &Event::new("demo_step_refused", format!("Demo could not switch the fan off: {refusal}"))
                    .severity(Severity::Warning)
                    .device(FAN),
            ),
        }
    }

    fn report(&self, elapsed: f64, temperature: f64, present: bool, fan_level: Option<u8>, running: bool) {
        let scenario = &self.scenario;
        let note = if running {
            scenario.notes.iter().rev().find(|(at, _)| *at <= elapsed).map_or("", |(_, text)| text)
        } else {
            "Finished. The live sensor is back in charge."
        };
        let status = json!({
            "type": "demo", "running": running, "scenario": scenario.id, "title": scenario.title,
            "elapsedSeconds": (elapsed.min(scenario.duration_s) * 10.0).round() / 10.0,
            "durationSeconds": scenario.duration_s, "note": note, "temperatureC": two_decimals(temperature),
            "present": present, "fanLevel": fan_level, "timeScale": TIME_SCALE,
            "dwellSeconds": running.then(|| self.hub.live().timing.dwell_s),
            // Announced ahead, so the 3D view can have the person walk to the fan before it goes off.
            "userOffAtSeconds": scenario.user_off_at_s,
        });
        self.status.lock().unwrap_or_else(PoisonError::into_inner).clone_from(&status);
        self.hub.store.announce(status);
    }
}

pub fn two_decimals(value: f64) -> f64 {
    (value * 100.0).round() / 100.0
}
