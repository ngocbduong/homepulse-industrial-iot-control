//! The one place the hub asks "what time is it?", so that the conformance tests can move time instead of sleeping.
use chrono::{DateTime, SubsecRound, Utc};

pub type Time = DateTime<Utc>;

#[cfg(feature = "testkit")]
pub static OFFSET_MS: std::sync::atomic::AtomicI64 = std::sync::atomic::AtomicI64::new(0);

pub fn now() -> Time {
    // Microseconds are what the database keeps; a finer value would not compare equal to itself after a round trip.
    let now = Utc::now().trunc_subsecs(6);
    #[cfg(feature = "testkit")]
    let now = now + chrono::TimeDelta::milliseconds(OFFSET_MS.load(std::sync::atomic::Ordering::SeqCst));
    now
}

/// Always the same width and zone, so that comparing the texts in SQL compares the times.
pub fn iso(time: Time) -> String {
    time.format("%Y-%m-%dT%H:%M:%S%.6f+00:00").to_string()
}

pub fn parse(text: &str) -> Option<Time> {
    DateTime::parse_from_rfc3339(text).ok().map(|time| time.to_utc())
}

pub fn seconds_between(earlier: Time, later: Time) -> f64 {
    (later - earlier).as_seconds_f64()
}
