//! SQLite. Every statement the hub runs is in this file; everything else asks for things by name.
use std::path::Path;
use std::sync::{Mutex, MutexGuard, OnceLock, PoisonError};

use chrono::Utc;
use homepulse_rules::{HomeState, Override};
use rusqlite::{Connection, OptionalExtension, Row, Transaction, named_params, params};
use serde_json::{Map, Value, json};

use crate::clock::{self, Time, iso};
use crate::cloud;
use crate::error::{Error, Result};
use crate::model::{
    BACKUP_SENSOR, Command, CommandStatus, Device, DeviceKind, DeviceState, Event, FAN, Role, SENSOR, User,
};

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, room TEXT NOT NULL,
    online INTEGER NOT NULL, last_seen TEXT, state_json TEXT NOT NULL, boot_id INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT NOT NULL, sequence INTEGER NOT NULL,
    timestamp_ms INTEGER NOT NULL, state_json TEXT NOT NULL, boot_id INTEGER NOT NULL DEFAULT 0,
    UNIQUE(device_id, boot_id, sequence)
);
CREATE TABLE IF NOT EXISTS commands (
    id TEXT PRIMARY KEY, device_id TEXT NOT NULL, command TEXT NOT NULL, level INTEGER,
    actor TEXT NOT NULL, reason TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL,
    requested_by TEXT, expires_at_ms INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, type TEXT NOT NULL, severity TEXT NOT NULL, device_id TEXT,
    message TEXT NOT NULL, details_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, role TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS home_state (
    id INTEGER PRIMARY KEY CHECK (id = 1), state TEXT NOT NULL, since TEXT, last_presence TEXT
);
INSERT OR IGNORE INTO home_state VALUES (1, 'away', NULL, NULL);
CREATE TABLE IF NOT EXISTS automation_overrides (
    device_id TEXT PRIMARY KEY, mode TEXT NOT NULL, since TEXT NOT NULL, username TEXT
);
-- Reports waiting for the cloud. Written in the same transaction as the thing they report, so a crash cannot separate
-- the two. AUTOINCREMENT: a number is never used twice, which is what lets the other side recognise repeats.
CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outbox_stream (id INTEGER PRIMARY KEY CHECK (id = 1), stream TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at);
CREATE INDEX IF NOT EXISTS idx_telemetry_device ON telemetry(device_id, timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_commands_device ON commands(device_id, created_at);
CREATE INDEX IF NOT EXISTS idx_commands_pending ON commands(created_at) WHERE status = 'pending';
";

const DEFAULT_DEVICES: [(&str, &str, DeviceKind, &str); 5] = [
    (FAN, "Living Room Fan", DeviceKind::Fan, "Living room"),
    ("light-desk-01", "Desk Light", DeviceKind::Light, "Study"),
    (SENSOR, "Environment Sensor", DeviceKind::Sensor, "Living room"),
    (BACKUP_SENSOR, "Backup Sensor", DeviceKind::Sensor, "Living room"),
    ("plug-demo-01", "Demo Smart Plug", DeviceKind::SmartPlug, "Kitchen"),
];

pub const PURGE_BATCH: usize = 10_000;
/// About three days of reports from five devices. Beyond it the oldest go: a cloud outage must not fill the disk.
const OUTBOX_LIMIT: i64 = 700_000;

pub struct Report<'a> {
    pub device_id: &'a str,
    pub boot_id: i64,
    pub sequence: i64,
    pub timestamp_ms: i64,
    pub state: &'a DeviceState,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Origin {
    Device,
    /// Made up by a demo scenario: shown on screen, never sent to the cloud as if it had been measured.
    Demo,
}

pub struct Home {
    pub state: HomeState,
    pub since: Option<Time>,
    pub last_presence: Option<Time>,
}

type Observer = Box<dyn Fn(Value) + Send + Sync>;

pub struct Store {
    /// One connection, always open. SQLite allows one writer at a time anyway, and the statements here take microseconds.
    connection: Mutex<Connection>,
    observer: OnceLock<Observer>,
    to_cloud: bool,
}

impl Store {
    pub fn open(path: &str, to_cloud: bool) -> Result<Self> {
        if let Some(folder) = Path::new(path).parent() {
            std::fs::create_dir_all(folder)
                .map_err(|error| Error::Internal(format!("{}: {error}", folder.display())))?;
        }
        let mut connection = Connection::open(path)?;
        // The log makes a write one append instead of two rewrites, and a crash cannot leave a half-written page.
        connection.pragma_update(None, "journal_mode", "WAL")?;
        connection.set_prepared_statement_cache_capacity(64);
        let tx = connection.transaction()?;
        tx.execute_batch(SCHEMA)?;
        if tx.query_row("SELECT COUNT(*) FROM devices", [], |row| row.get::<_, i64>(0))? == 0 {
            for (id, name, kind, room) in DEFAULT_DEVICES {
                tx.execute(
                    "INSERT INTO devices (id, name, kind, room, online, state_json) VALUES (?, ?, ?, ?, 0, ?)",
                    params![id, name, kind, room, to_json(&DeviceState::default())?],
                )?;
            }
        }
        tx.execute("INSERT OR IGNORE INTO outbox_stream VALUES (1, ?)", [hex::encode(rand::random::<[u8; 8]>())])?;
        tx.commit()?;
        Ok(Self { connection: Mutex::new(connection), observer: OnceLock::new(), to_cloud })
    }

    /// Called after every change that realtime clients should see. The store stays unaware of who is listening.
    pub fn observe(&self, observer: impl Fn(Value) + Send + Sync + 'static) {
        assert!(self.observer.set(Box::new(observer)).is_ok(), "the store has one observer, set once at start");
    }

    pub fn announce(&self, change: Value) {
        if let Some(observer) = self.observer.get() {
            observer(change);
        }
    }

    /// Folds the write-ahead log into the database file, so that the file alone is complete after a clean stop.
    pub fn close(&self) {
        if let Err(error) = self.lock().execute_batch("PRAGMA wal_checkpoint(TRUNCATE)") {
            println!("[store] could not fold the log into the database: {error}");
        }
    }

    fn lock(&self) -> MutexGuard<'_, Connection> {
        // A panic while the lock was held has rolled its transaction back, so the connection itself is still sound.
        self.connection.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn queue(&self, tx: &Transaction, topic: &str, payload: &Value) -> Result<()> {
        if self.to_cloud {
            tx.prepare_cached("INSERT INTO outbox (topic, payload) VALUES (?, ?)")?
                .execute(params![topic, payload.to_string()])?;
        }
        Ok(())
    }

    // ---- devices ---------------------------------------------------------------------------------------------------
    pub fn devices(&self) -> Result<Vec<Device>> {
        rows(&self.lock(), "SELECT * FROM devices ORDER BY room, name", [], device)
    }

    pub fn device(&self, id: &str) -> Result<Option<Device>> {
        row(&self.lock(), "SELECT * FROM devices WHERE id = ?", [id], device)
    }

    /// Stores a report. Returns true when it is the first one after the device restarted.
    pub fn save_report(&self, report: &Report, origin: Origin) -> Result<bool> {
        let last_seen = iso(clock::now());
        let state = to_json(report.state)?;
        let mut connection = self.lock();
        let tx = connection.transaction()?;
        let before: Option<(i64, bool)> = tx
            .prepare_cached("SELECT boot_id, online FROM devices WHERE id = ?")?
            .query_row([report.device_id], |row| Ok((row.get(0)?, row.get(1)?)))
            .optional()?;
        // A redelivered message is identical, down to its timestamp. The same numbers with another timestamp come from a
        // device that lost its boot counter (erased flash, replaced board) and counts from 1 again: that report is new,
        // and takes the place of the old one.
        let stored = tx
            .prepare_cached(
                "INSERT INTO telemetry (device_id, sequence, timestamp_ms, state_json, boot_id) VALUES (?, ?, ?, ?, ?)
                 ON CONFLICT(device_id, boot_id, sequence) DO UPDATE SET timestamp_ms = excluded.timestamp_ms,
                 state_json = excluded.state_json WHERE timestamp_ms <> excluded.timestamp_ms",
            )?
            .execute(params![report.device_id, report.sequence, report.timestamp_ms, state, report.boot_id])?;
        if stored != 1 {
            return Err(Error::DuplicateTelemetry);
        }
        tx.prepare_cached("UPDATE devices SET online = 1, last_seen = ?, state_json = ?, boot_id = ? WHERE id = ?")?
            .execute(params![last_seen, state, report.boot_id, report.device_id])?;
        if origin == Origin::Device {
            let shared = cloud::telemetry(report.device_id, report.timestamp_ms, report.state);
            self.queue(&tx, cloud::TELEMETRY_TOPIC, &shared)?;
        }
        tx.commit()?;
        drop(connection);
        if matches!(before, Some((_, false))) {
            self.announce(json!({ "type": "device_status", "deviceId": report.device_id, "online": true }));
        }
        self.announce(json!({ "type": "telemetry", "deviceId": report.device_id, "sequence": report.sequence,
                              "timestampMs": report.timestamp_ms, "lastSeen": last_seen, "state": report.state }));
        // Boot 0 means "this device does not report boot numbers", so 0 -> n is not evidence of a restart.
        Ok(matches!(before, Some((boot_id, _)) if boot_id != 0 && boot_id != report.boot_id))
    }

    pub fn save_device_state(&self, id: &str, state: &DeviceState) -> Result<()> {
        self.lock().execute("UPDATE devices SET state_json = ? WHERE id = ?", params![to_json(state)?, id])?;
        self.announce(json!({ "type": "device_state", "deviceId": id, "state": state }));
        Ok(())
    }

    /// Returns true if it changed what the hub believed.
    pub fn set_online(&self, id: &str, online: bool) -> Result<bool> {
        let sql = "UPDATE devices SET online = ?1 WHERE id = ?2 AND online <> ?1";
        let changed = self.lock().execute(sql, params![online, id])? == 1;
        if changed {
            self.announce(json!({ "type": "device_status", "deviceId": id, "online": online }));
        }
        Ok(changed)
    }

    /// Marks devices not heard from since `cutoff` as offline and returns them.
    pub fn mark_silent_offline(&self, cutoff: Time) -> Result<Vec<String>> {
        let sql = "UPDATE devices SET online = 0 WHERE online = 1 AND last_seen < ? RETURNING id";
        rows(&self.lock(), sql, [iso(cutoff)], |row| row.get(0))
    }

    pub fn recent_reports(&self, device_id: &str) -> Result<Vec<Value>> {
        let sql = "SELECT sequence, timestamp_ms, state_json FROM telemetry WHERE device_id = ?
                   ORDER BY timestamp_ms DESC LIMIT 60";
        let mut reports = rows(&self.lock(), sql, [device_id], |row| {
            let mut report: Map<String, Value> = json_column(row, "state_json")?;
            report.insert("sequence".into(), row.get::<_, i64>("sequence")?.into());
            report.insert("timestampMs".into(), row.get::<_, i64>("timestamp_ms")?.into());
            Ok(Value::Object(report))
        })?;
        reports.reverse();
        Ok(reports)
    }

    /// In small transactions, so that a first clean-up of months of data does not keep the devices waiting.
    pub fn delete_reports_before(&self, cutoff_ms: i64, batch: usize) -> Result<usize> {
        let sql = "DELETE FROM telemetry WHERE id IN (SELECT id FROM telemetry WHERE device_id IN
                   (SELECT id FROM devices) AND timestamp_ms < ? LIMIT ?)";
        let mut total = 0;
        loop {
            let deleted = self.lock().execute(sql, params![cutoff_ms, i64::try_from(batch).unwrap_or(i64::MAX)])?;
            total += deleted;
            if deleted < batch {
                return Ok(total);
            }
        }
    }

    // ---- commands --------------------------------------------------------------------------------------------------
    pub fn add_command(&self, command: &Command) -> Result<()> {
        self.lock().execute(
            "INSERT INTO commands (id, device_id, command, level, actor, reason, status, created_at, requested_by,
             expires_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            params![
                command.id,
                command.device_id,
                command.command,
                command.level,
                command.actor,
                command.reason,
                command.status,
                iso(command.created_at),
                command.requested_by,
                command.expires_at_ms
            ],
        )?;
        self.announce(json!({ "type": "command", "command": command }));
        Ok(())
    }

    pub fn command(&self, id: &str) -> Result<Option<Command>> {
        row(&self.lock(), "SELECT * FROM commands WHERE id = ?", [id], command)
    }

    /// Atomically moves a command out of "pending". Returns false if it was already resolved.
    pub fn resolve_command(&self, id: &str, status: CommandStatus) -> Result<bool> {
        let sql = "UPDATE commands SET status = ? WHERE id = ? AND status = 'pending'";
        Ok(self.lock().execute(sql, params![status, id])? == 1)
    }

    pub fn pending_commands(&self) -> Result<Vec<Command>> {
        let sql = "SELECT * FROM commands WHERE status = 'pending' ORDER BY created_at LIMIT 100";
        rows(&self.lock(), sql, [], command)
    }

    pub fn has_pending_command(&self, device_id: &str) -> Result<bool> {
        let sql = "SELECT EXISTS (SELECT 1 FROM commands WHERE status = 'pending' AND device_id = ?)";
        Ok(self.lock().query_row(sql, [device_id], |row| row.get(0))?)
    }

    /// Cancels pending commands whose time has passed and returns them.
    pub fn expire_commands(&self, now: Time) -> Result<Vec<Command>> {
        let sql = "UPDATE commands SET status = 'timed_out' WHERE status = 'pending' AND expires_at_ms < ? RETURNING *";
        rows(&self.lock(), sql, [now.timestamp_millis()], command)
    }

    pub fn last_command_time(&self, device_id: &str) -> Result<Option<Time>> {
        self.time("SELECT MAX(created_at) FROM commands WHERE device_id = ?", device_id)
    }

    pub fn last_user_command_time(&self, device_id: &str) -> Result<Option<Time>> {
        self.time("SELECT MAX(created_at) FROM commands WHERE device_id = ? AND actor = 'user'", device_id)
    }

    fn time(&self, sql: &str, device_id: &str) -> Result<Option<Time>> {
        let text: Option<String> = self.lock().query_row(sql, [device_id], |row| row.get(0))?;
        Ok(text.as_deref().and_then(clock::parse))
    }

    // ---- audit trail -----------------------------------------------------------------------------------------------
    pub fn add_event(&self, event: &Event) -> Result<()> {
        let mut connection = self.lock();
        let tx = connection.transaction()?;
        tx.prepare_cached(
            "INSERT INTO events (id, type, severity, device_id, message, details_json, created_at)
             VALUES (?, ?, ?, ?, ?, ?, ?)",
        )?
        .execute(params![
            event.id,
            event.kind,
            event.severity,
            event.device_id,
            event.message,
            event.details.to_string(),
            iso(event.created_at)
        ])?;
        if let Some(shared) = cloud::event(event) {
            self.queue(&tx, cloud::EVENTS_TOPIC, &shared)?;
        }
        tx.commit()?;
        drop(connection);
        self.announce(json!({ "type": "event", "event": event }));
        Ok(())
    }

    pub fn events(&self, limit: u32) -> Result<Vec<Event>> {
        rows(&self.lock(), "SELECT * FROM events ORDER BY created_at DESC LIMIT ?", [limit], |row| {
            Ok(Event {
                id: row.get("id")?,
                kind: row.get("type")?,
                severity: row.get("severity")?,
                device_id: row.get("device_id")?,
                message: row.get("message")?,
                details: json_column(row, "details_json")?,
                created_at: time_column(row, "created_at")?.unwrap_or_default(),
            })
        })
    }

    pub fn count_events_since(&self, kind: &str, device_id: &str, cutoff: Time) -> Result<i64> {
        let sql = "SELECT COUNT(*) FROM events WHERE type = ? AND device_id = ? AND created_at >= ?";
        Ok(self.lock().query_row(sql, params![kind, device_id, iso(cutoff)], |row| row.get(0))?)
    }

    pub fn count_alerts_since(&self, cutoff: Time) -> Result<i64> {
        let sql = "SELECT COUNT(*) FROM events WHERE severity IN ('warning', 'critical') AND created_at >= ?";
        Ok(self.lock().query_row(sql, [iso(cutoff)], |row| row.get(0))?)
    }

    // ---- home state and manual overrides ---------------------------------------------------------------------------
    pub fn home(&self) -> Result<Home> {
        let sql = "SELECT state, since, last_presence FROM home_state WHERE id = 1";
        Ok(self.lock().query_row(sql, [], |row| {
            Ok(Home {
                state: HomeState::parse(&row.get::<_, String>("state")?).unwrap_or(HomeState::Away),
                since: time_column(row, "since")?,
                last_presence: time_column(row, "last_presence")?,
            })
        })?)
    }

    pub fn set_home(&self, home: &Home, changed: bool) -> Result<()> {
        let since = home.since.map(iso);
        self.lock().execute(
            "UPDATE home_state SET state = ?, since = ?, last_presence = ? WHERE id = 1",
            params![home.state.as_str(), since, home.last_presence.map(iso)],
        )?;
        if changed {
            self.announce(json!({ "type": "home", "state": home.state.as_str(), "since": since }));
        }
        Ok(())
    }

    pub fn override_of(&self, device_id: &str) -> Result<Option<Override>> {
        let sql = "SELECT mode FROM automation_overrides WHERE device_id = ?";
        let mode: Option<String> = row(&self.lock(), sql, [device_id], |row| row.get(0))?;
        Ok(mode.as_deref().and_then(Override::parse))
    }

    /// Device id to mode, as the clients expect it.
    pub fn overrides(&self) -> Result<Map<String, Value>> {
        let all = rows(&self.lock(), "SELECT device_id, mode FROM automation_overrides", [], |row| {
            Ok((row.get(0)?, Value::String(row.get(1)?)))
        })?;
        Ok(all.into_iter().collect())
    }

    pub fn set_override(&self, device_id: &str, mode: Override, username: Option<&str>) -> Result<()> {
        self.lock().execute(
            "INSERT OR REPLACE INTO automation_overrides (device_id, mode, since, username) VALUES (?, ?, ?, ?)",
            params![device_id, mode.as_str(), iso(clock::now()), username],
        )?;
        self.announce(json!({ "type": "automation_override", "deviceId": device_id, "mode": mode.as_str() }));
        Ok(())
    }

    pub fn clear_override(&self, device_id: &str) -> Result<bool> {
        let removed = self.lock().execute("DELETE FROM automation_overrides WHERE device_id = ?", [device_id])? == 1;
        if removed {
            self.announce(json!({ "type": "automation_override", "deviceId": device_id, "mode": null }));
        }
        Ok(removed)
    }

    pub fn clear_overrides(&self) -> Result<()> {
        for device_id in self.overrides()?.keys() {
            self.clear_override(device_id)?;
        }
        Ok(())
    }

    // ---- people ----------------------------------------------------------------------------------------------------
    pub fn has_users(&self) -> Result<bool> {
        Ok(self.lock().query_row("SELECT EXISTS (SELECT 1 FROM users)", [], |row| row.get(0))?)
    }

    /// Returns false if the name is taken.
    pub fn add_user(&self, username: &str, password_hash: &str, role: Role) -> Result<bool> {
        let sql = "INSERT OR IGNORE INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)";
        Ok(self.lock().execute(sql, params![username, password_hash, role, iso(clock::now())])? == 1)
    }

    pub fn password_hash(&self, username: &str) -> Result<Option<String>> {
        row(&self.lock(), "SELECT password_hash FROM users WHERE username = ?", [username], |row| row.get(0))
    }

    pub fn add_session(&self, token_hash: &str, username: &str, expires_at: Time) -> Result<()> {
        let connection = self.lock();
        connection.execute("DELETE FROM sessions WHERE expires_at < ?", [iso(Utc::now())])?;
        connection.execute("INSERT INTO sessions VALUES (?, ?, ?)", params![token_hash, username, iso(expires_at)])?;
        Ok(())
    }

    pub fn session_user(&self, token_hash: &str) -> Result<Option<User>> {
        let sql = "SELECT u.username, u.role FROM sessions s JOIN users u ON u.username = s.username
                   WHERE s.token_hash = ? AND s.expires_at >= ?";
        row(&self.lock(), sql, params![token_hash, iso(Utc::now())], |row| {
            Ok(User { username: row.get(0)?, role: row.get(1)? })
        })
    }

    pub fn delete_session(&self, token_hash: &str) -> Result<()> {
        self.lock().execute("DELETE FROM sessions WHERE token_hash = ?", [token_hash])?;
        Ok(())
    }

    // ---- reports waiting for the cloud -----------------------------------------------------------------------------
    /// Names this database. Numbers start again in a new one, and the other side must not take them for repeats.
    pub fn outbox_stream(&self) -> Result<String> {
        Ok(self.lock().query_row("SELECT stream FROM outbox_stream WHERE id = 1", [], |row| row.get(0))?)
    }

    /// The oldest reports, as (number, topic, payload).
    pub fn outbox(&self, limit: u32) -> Result<Vec<(i64, String, Value)>> {
        rows(&self.lock(), "SELECT * FROM outbox ORDER BY id LIMIT ?", [limit], |row| {
            Ok((row.get("id")?, row.get("topic")?, json_column(row, "payload")?))
        })
    }

    pub fn delete_outbox_through(&self, number: i64) -> Result<()> {
        self.lock().execute("DELETE FROM outbox WHERE id <= ?", [number])?;
        Ok(())
    }

    /// Drops the oldest reports beyond the limit and returns how many.
    pub fn trim_outbox(&self) -> Result<usize> {
        let sql = "DELETE FROM outbox WHERE id <= (SELECT MAX(id) FROM outbox) - :limit";
        Ok(self.lock().execute(sql, named_params! { ":limit": OUTBOX_LIMIT })?)
    }
}

// ---- reading rows ----------------------------------------------------------------------------------------------------
fn rows<T>(
    connection: &Connection,
    sql: &str,
    params: impl rusqlite::Params,
    read: impl FnMut(&Row) -> rusqlite::Result<T>,
) -> Result<Vec<T>> {
    Ok(connection.prepare_cached(sql)?.query_map(params, read)?.collect::<rusqlite::Result<_>>()?)
}

fn row<T>(
    connection: &Connection,
    sql: &str,
    params: impl rusqlite::Params,
    read: impl FnOnce(&Row) -> rusqlite::Result<T>,
) -> Result<Option<T>> {
    Ok(connection.prepare_cached(sql)?.query_row(params, read).optional()?)
}

fn to_json(value: &impl serde::Serialize) -> Result<String> {
    serde_json::to_string(value).map_err(|error| Error::Internal(error.to_string()))
}

fn json_column<T: serde::de::DeserializeOwned>(row: &Row, name: &str) -> rusqlite::Result<T> {
    serde_json::from_str(&row.get::<_, String>(name)?)
        .map_err(|error| rusqlite::Error::FromSqlConversionFailure(0, rusqlite::types::Type::Text, Box::new(error)))
}

fn time_column(row: &Row, name: &str) -> rusqlite::Result<Option<Time>> {
    Ok(row.get::<_, Option<String>>(name)?.as_deref().and_then(clock::parse))
}

fn device(row: &Row) -> rusqlite::Result<Device> {
    Ok(Device {
        id: row.get("id")?,
        name: row.get("name")?,
        kind: row.get("kind")?,
        room: row.get("room")?,
        online: row.get("online")?,
        boot_id: row.get("boot_id")?,
        last_seen: time_column(row, "last_seen")?,
        state: json_column(row, "state_json")?,
    })
}

fn command(row: &Row) -> rusqlite::Result<Command> {
    Ok(Command {
        id: row.get("id")?,
        device_id: row.get("device_id")?,
        command: row.get("command")?,
        level: row.get("level")?,
        actor: row.get("actor")?,
        requested_by: row.get("requested_by")?,
        reason: row.get("reason")?,
        status: row.get("status")?,
        created_at: time_column(row, "created_at")?.unwrap_or_default(),
        expires_at_ms: row.get("expires_at_ms")?,
    })
}
