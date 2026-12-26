//! What is kept, and how a report becomes part of it. No Kafka here: [`History::record`] takes a topic and bytes.
use std::fmt::Write;
use std::path::Path;

use rusqlite::{Connection, Transaction, params};
use serde::Deserialize;

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS progress (
    home TEXT, stream TEXT, topic TEXT, seq INTEGER NOT NULL, PRIMARY KEY (home, stream, topic)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hourly (
    home TEXT, device TEXT, hour_ms INTEGER, reports INTEGER NOT NULL, faults INTEGER NOT NULL,
    power_sum REAL NOT NULL, temperature_count INTEGER NOT NULL, temperature_sum REAL NOT NULL,
    temperature_min REAL, temperature_max REAL, PRIMARY KEY (home, device, hour_ms)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (
    home TEXT, id TEXT, type TEXT NOT NULL, severity TEXT NOT NULL, device TEXT, at_ms INTEGER NOT NULL,
    PRIMARY KEY (home, id)
) WITHOUT ROWID;
";
const HOUR_MS: i64 = 3_600_000;
const SCHEMA_VERSION: u32 = 1;

#[derive(Debug, PartialEq, Eq)]
pub enum Outcome {
    Kept,
    Repeat,
    Unreadable(String),
}

#[derive(Deserialize)]
struct Envelope<T> {
    schema: u32,
    home: String,
    stream: String,
    seq: i64,
    #[serde(flatten)]
    content: T,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Telemetry {
    device_id: String,
    timestamp_ms: i64,
    temperature_c: Option<f64>,
    power_w: f64,
    fault: Option<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Event {
    id: String,
    #[serde(rename = "type")]
    kind: String,
    severity: String,
    device_id: Option<String>,
    timestamp_ms: i64,
}

pub struct History(Connection);

impl History {
    pub fn open(path: &str) -> Result<Self, Box<dyn std::error::Error>> {
        if let Some(folder) = Path::new(path).parent() {
            std::fs::create_dir_all(folder)?;
        }
        let connection = Connection::open(path)?;
        connection.pragma_update(None, "journal_mode", "WAL")?;
        connection.execute_batch(SCHEMA)?;
        Ok(Self(connection))
    }

    pub fn record(&mut self, topic: &str, payload: &[u8]) -> rusqlite::Result<Outcome> {
        match topic {
            "homepulse.telemetry" => self.keep(topic, payload, add_telemetry),
            "homepulse.events" => self.keep(topic, payload, add_event),
            _ => Ok(Outcome::Unreadable("unknown topic".into())),
        }
    }

    fn keep<T: for<'a> Deserialize<'a>>(
        &mut self,
        topic: &str,
        payload: &[u8],
        add: fn(&Transaction, &str, &T) -> rusqlite::Result<()>,
    ) -> rusqlite::Result<Outcome> {
        let Envelope { schema, home, stream, seq, content } = match serde_json::from_slice::<Envelope<T>>(payload) {
            Ok(envelope) => envelope,
            Err(error) => return Ok(Outcome::Unreadable(error.to_string())),
        };
        if schema != SCHEMA_VERSION {
            return Ok(Outcome::Unreadable(format!("schema {schema} is not known here")));
        }
        let tx = self.0.transaction()?;
        let is_new = tx
            .prepare_cached(
                "INSERT INTO progress VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET seq = excluded.seq
                 WHERE seq < excluded.seq",
            )?
            .execute(params![home, stream, topic, seq])?
            == 1;
        if !is_new {
            return Ok(Outcome::Repeat);
        }
        add(&tx, &home, &content)?;
        tx.commit()?;
        Ok(Outcome::Kept)
    }

    /// A table for people.
    pub fn report(&self, home: Option<&str>, since_ms: i64) -> Result<String, Box<dyn std::error::Error>> {
        let mut text = String::new();
        writeln!(
            text,
            "{:<10} {:<22} {:<17} {:>7} {:>19} {:>8} {:>6}",
            "home", "device", "hour (UTC)", "reports", "min/avg/max °C", "avg W", "faults"
        )?;
        let mut hours = self.0.prepare(
            "SELECT * FROM hourly WHERE hour_ms >= ?1 AND home = ifnull(?2, home) ORDER BY home, device, hour_ms",
        )?;
        let mut rows = hours.query(params![since_ms - since_ms.rem_euclid(HOUR_MS), home])?;
        while let Some(row) = rows.next()? {
            let (reports, measured): (f64, f64) = (row.get("reports")?, row.get("temperature_count")?);
            let temperature = match (row.get::<_, Option<f64>>("temperature_min")?, row.get("temperature_max")?) {
                (Some(min), Some::<f64>(max)) => {
                    format!("{min:.1}/{:.1}/{max:.1}", row.get::<_, f64>("temperature_sum")? / measured)
                }
                _ => "-".into(),
            };
            writeln!(
                text,
                "{:<10} {:<22} {:<17} {reports:>7} {temperature:>19} {:>8.1} {:>6}",
                row.get::<_, String>("home")?,
                row.get::<_, String>("device")?,
                hour(row.get("hour_ms")?),
                row.get::<_, f64>("power_sum")? / reports,
                row.get::<_, i64>("faults")?
            )?;
        }
        writeln!(text, "\n{:<10} {:<28} {:<9} {:>6}", "home", "event", "severity", "count")?;
        let mut events = self.0.prepare(
            "SELECT home, type, severity, COUNT(*) FROM events WHERE at_ms >= ?1 AND home = ifnull(?2, home)
             GROUP BY home, type, severity ORDER BY home, type, severity",
        )?;
        let mut rows = events.query(params![since_ms, home])?;
        while let Some(row) = rows.next()? {
            writeln!(
                text,
                "{:<10} {:<28} {:<9} {:>6}",
                row.get::<_, String>(0)?,
                row.get::<_, String>(1)?,
                row.get::<_, String>(2)?,
                row.get::<_, i64>(3)?
            )?;
        }
        Ok(text)
    }
}

fn hour(at_ms: i64) -> String {
    chrono::DateTime::from_timestamp_millis(at_ms).unwrap_or_default().format("%Y-%m-%d %H:00").to_string()
}

fn add_telemetry(tx: &Transaction, home: &str, report: &Telemetry) -> rusqlite::Result<()> {
    let faulty = report.fault.as_ref().is_some_and(|fault| fault != "none");
    let hour_ms = report.timestamp_ms - report.timestamp_ms.rem_euclid(HOUR_MS);
    tx.prepare_cached(
        "INSERT INTO hourly VALUES (?1, ?2, ?3, 1, ?4, ?5, ?6 IS NOT NULL, ifnull(?6, 0), ?6, ?6)
         ON CONFLICT DO UPDATE SET reports = reports + 1, faults = faults + excluded.faults,
            power_sum = power_sum + excluded.power_sum,
            temperature_count = temperature_count + excluded.temperature_count,
            temperature_sum = temperature_sum + excluded.temperature_sum,
            temperature_min = min(ifnull(temperature_min, excluded.temperature_min),
                                  ifnull(excluded.temperature_min, temperature_min)),
            temperature_max = max(ifnull(temperature_max, excluded.temperature_max),
                                  ifnull(excluded.temperature_max, temperature_max))",
    )?
    .execute(params![home, report.device_id, hour_ms, faulty, report.power_w, report.temperature_c])?;
    Ok(())
}

fn add_event(tx: &Transaction, home: &str, event: &Event) -> rusqlite::Result<()> {
    tx.prepare_cached("INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?, ?)")?.execute(params![
        home,
        event.id,
        event.kind,
        event.severity,
        event.device_id,
        event.timestamp_ms
    ])?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn telemetry(home: &str, stream: &str, seq: i64, temperature: Option<f64>, power: f64) -> Vec<u8> {
        json!({ "schema": 1, "home": home, "stream": stream, "seq": seq, "deviceId": "fan", "timestampMs": 7_200_500,
                "temperatureC": temperature, "humidityPct": null, "powerW": power, "fault": "none" })
        .to_string()
        .into_bytes()
    }

    fn row(history: &History, home: &str) -> (i64, f64, i64, f64, Option<f64>, Option<f64>, i64) {
        let sql =
            "SELECT reports, power_sum, temperature_count, temperature_sum, temperature_min, temperature_max, hour_ms
                   FROM hourly WHERE home = ?";
        let read = |row: &rusqlite::Row| {
            Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?, row.get(4)?, row.get(5)?, row.get(6)?))
        };
        history.0.query_row(sql, [home], read).expect("one hour")
    }

    #[test]
    fn a_report_that_comes_twice_counts_once() {
        let mut history = History::open(":memory:").expect("open");
        let mut send = |bytes: &[u8]| history.record("homepulse.telemetry", bytes).expect("record");
        let (first, second) = (telemetry("a", "s", 1, Some(20.0), 10.0), telemetry("a", "s", 2, None, 30.0));
        assert_eq!(send(&first), Outcome::Kept);
        assert_eq!(send(&second), Outcome::Kept);
        assert_eq!(send(&first), Outcome::Repeat); // the hub crashed and sent both again
        assert_eq!(send(&second), Outcome::Repeat);
        assert_eq!(send(&telemetry("a", "s", 3, Some(30.0), 20.0)), Outcome::Kept);
        assert_eq!(row(&history, "a"), (3, 60.0, 2, 50.0, Some(20.0), Some(30.0), 7_200_000));
    }

    #[test]
    fn another_home_or_a_new_database_starts_its_own_count() {
        let mut history = History::open(":memory:").expect("open");
        for (home, stream) in [("a", "s1"), ("b", "s1"), ("a", "s2")] {
            let bytes = telemetry(home, stream, 1, None, 1.0);
            assert_eq!(history.record("homepulse.telemetry", &bytes).expect("record"), Outcome::Kept);
        }
        assert_eq!((row(&history, "a").0, row(&history, "b").0), (2, 1));
        assert_eq!(row(&history, "a").4, None); // never measured is not zero degrees
    }

    #[test]
    fn unreadable_messages_are_skipped_and_leave_no_trace() {
        let mut history = History::open(":memory:").expect("open");
        let newer =
            br#"{"schema":2,"home":"a","stream":"s","seq":9,"id":"e","type":"t","severity":"info","timestampMs":1}"#;
        for (topic, bytes) in [
            ("homepulse.telemetry", &b"not json"[..]),
            ("homepulse.telemetry", b""),
            ("homepulse.events", br#"{"schema":1,"home":"a"}"#),
            ("homepulse.events", newer),
            ("other", b"{}"),
        ] {
            assert!(matches!(history.record(topic, bytes).expect("record"), Outcome::Unreadable(_)));
        }
        let kept: i64 = history.0.query_row("SELECT COUNT(*) FROM progress", [], |row| row.get(0)).expect("count");
        assert_eq!(kept, 0);
    }
}
