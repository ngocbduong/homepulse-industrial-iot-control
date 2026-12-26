//! What may leave the home. One pure place, so that "what does the cloud know about us?" can be answered by reading it.
//!
//! Presence never leaves: neither the sensor's `level` nor the home state is copied. Neither do names, addresses,
//! messages or details of events. (Power use still says something about habits; whoever runs the cloud side should know.)
use serde_json::{Value, json};

use crate::model::{DeviceState, Event};

pub const TELEMETRY_TOPIC: &str = "homepulse.telemetry";
pub const EVENTS_TOPIC: &str = "homepulse.events";

/// A list of what is allowed rather than of what is not: a new kind of event stays at home until someone decides.
const SHARED_EVENTS: [&str; 11] = [
    "automation_paused",
    "command_rejected",
    "command_timed_out",
    "device_offline",
    "device_online",
    "device_restarted",
    "hub_started",
    "security_ack_wrong_device",
    "security_drill",
    "security_login_failed",
    "sensing_source_changed",
];

pub fn telemetry(device_id: &str, timestamp_ms: i64, state: &DeviceState) -> Value {
    json!({ "deviceId": device_id, "timestampMs": timestamp_ms, "temperatureC": state.temperature_c,
            "humidityPct": state.humidity_pct, "powerW": state.power_w, "fault": state.fault })
}

pub fn event(event: &Event) -> Option<Value> {
    SHARED_EVENTS.contains(&event.kind.as_str()).then(|| {
        json!({ "id": event.id, "type": event.kind, "severity": event.severity, "deviceId": event.device_id,
                "timestampMs": event.created_at.timestamp_millis() })
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn presence_and_people_stay_at_home() {
        let someone_is_home = DeviceState { on: true, level: 1, temperature_c: Some(28.0), ..DeviceState::default() };
        let nobody_is_home = DeviceState { level: 0, ..someone_is_home.clone() };
        assert_eq!(telemetry("s", 1, &someone_is_home), telemetry("s", 1, &nobody_is_home));

        assert!(event(&Event::new("home_state_changed", "Everyone left.")).is_none());
        assert!(event(&Event::new("some_future_event", "?")).is_none());
        let failed = Event::new("security_login_failed", "Failed login attempt")
            .details(json!({ "username": "alice", "address": "192.0.2.7" }));
        let shared = event(&failed).expect("shared").to_string();
        assert!(!shared.contains("alice") && !shared.contains("192.0.2.7"), "{shared}");
    }
}
