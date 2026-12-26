//! What the hub talks about: devices, commands, events, people. Field names are the wire format the web clients and the
//! devices already use, which is why some are camelCase and some are not.
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::clock::{self, Time};
use crate::error::{Error, Result};

pub const SENSOR: &str = "sensor-livingroom-01";
pub const BACKUP_SENSOR: &str = "sensor-livingroom-02";
pub const FAN: &str = "fan-livingroom-01";

pub const COMMAND_TTL_S: i64 = 30;
pub const MAX_LEVEL: u8 = 3;

/// An enum stored and sent as text. `serde` and the database use the same names.
macro_rules! text_enum {
    ($name:ident { $($variant:ident = $text:literal),+ $(,)? }) => {
        #[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
        pub enum $name { $(#[serde(rename = $text)] $variant),+ }

        impl $name {
            pub const fn as_str(self) -> &'static str {
                match self { $(Self::$variant => $text),+ }
            }
        }

        impl rusqlite::ToSql for $name {
            fn to_sql(&self, target: rusqlite::types::Assign) -> rusqlite::Result<()> {
                self.as_str().to_sql(target)
            }
        }

        impl rusqlite::types::FromSql for $name {
            fn column_result(value: rusqlite::types::ValueRef<'_>) -> rusqlite::types::FromSqlResult<Self> {
                match value.as_str()? {
                    $($text => Ok(Self::$variant),)+
                    _ => Err(rusqlite::types::FromSqlError::InvalidType),
                }
            }
        }
    };
}

text_enum!(DeviceKind { Fan = "fan", Light = "light", Sensor = "sensor", SmartPlug = "smart_plug" });
text_enum!(CommandName { On = "on", Off = "off", SetLevel = "setLevel" });
text_enum!(CommandStatus {
    Pending = "pending",
    Acknowledged = "acknowledged",
    Rejected = "rejected",
    TimedOut = "timed_out",
});
text_enum!(Actor { User = "user", Automation = "automation" });
text_enum!(Severity { Info = "info", Warning = "warning", Critical = "critical" });
// Ordered: a role may do everything the roles before it may.
text_enum!(Role { Guest = "guest", Member = "member", Owner = "owner" });

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    Off,
    Starting,
    Running,
    FaultLockout,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Fault {
    None,
    OverTemperature,
    OverCurrent,
    SensorTimeout,
    BootLoop,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct DeviceState {
    pub on: bool,
    pub level: u8,
    pub temperature_c: Option<f64>,
    pub humidity_pct: Option<f64>,
    pub power_w: f64,
    pub mode: Option<Mode>,
    pub fault: Option<Fault>,
}

impl DeviceState {
    pub fn check(&self) -> Result<()> {
        if self.level > MAX_LEVEL {
            return Err(Error::InvalidMessage(format!("level {} is outside 0..{MAX_LEVEL}", self.level)));
        }
        if self.power_w < 0.0 {
            return Err(Error::InvalidMessage("power is negative".into()));
        }
        Ok(())
    }

    pub fn locked_out(&self) -> bool {
        self.mode == Some(Mode::FaultLockout)
    }

    pub fn running_level(&self) -> u8 {
        if self.on { self.level } else { 0 }
    }
}

mod iso {
    use super::{Time, clock};
    use serde::Serializer;

    pub fn serialize<S: Serializer>(time: &Time, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&clock::iso(*time))
    }

    pub mod option {
        use super::{Serializer, Time, clock};

        #[allow(clippy::ref_option, reason = "the signature is serde's")]
        pub fn serialize<S: Serializer>(time: &Option<Time>, serializer: S) -> Result<S::Ok, S::Error> {
            serializer.serialize_some(&time.map(clock::iso))
        }
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct Device {
    pub id: String,
    pub name: String,
    pub kind: DeviceKind,
    pub room: String,
    pub online: bool,
    pub boot_id: i64,
    #[serde(with = "iso::option")]
    pub last_seen: Option<Time>,
    pub state: DeviceState,
}

#[derive(Clone, Debug, Serialize)]
pub struct Command {
    pub id: String,
    pub device_id: String,
    pub command: CommandName,
    pub level: Option<u8>,
    pub actor: Actor,
    pub requested_by: Option<String>,
    pub reason: Option<String>,
    pub status: CommandStatus,
    #[serde(with = "iso")]
    pub created_at: Time,
    /// A command is a wish for now. Past this moment the hub cancels it and the device refuses it.
    pub expires_at_ms: i64,
}

impl Command {
    fn new(device_id: &str, command: CommandName, level: Option<u8>, actor: Actor) -> Self {
        let created_at = clock::now();
        Self {
            id: new_id("cmd"),
            device_id: device_id.into(),
            command,
            level,
            actor,
            requested_by: None,
            reason: None,
            status: CommandStatus::Pending,
            created_at,
            expires_at_ms: created_at.timestamp_millis() + COMMAND_TTL_S * 1000,
        }
    }

    pub fn from_user(device_id: &str, command: CommandName, level: Option<u8>, username: &str) -> Self {
        Self { requested_by: Some(username.into()), ..Self::new(device_id, command, level, Actor::User) }
    }

    pub fn from_automation(device_id: &str, level: u8, reason: &str) -> Self {
        Self {
            reason: Some(reason.into()),
            ..Self::new(device_id, CommandName::SetLevel, Some(level), Actor::Automation)
        }
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct Event {
    pub id: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub severity: Severity,
    pub device_id: Option<String>,
    pub message: String,
    pub details: Value,
    #[serde(with = "iso")]
    pub created_at: Time,
}

impl Event {
    pub fn new(kind: &str, message: impl Into<String>) -> Self {
        Self {
            id: new_id("evt"),
            kind: kind.into(),
            severity: Severity::Info,
            device_id: None,
            message: message.into(),
            details: Value::Object(serde_json::Map::new()),
            created_at: clock::now(),
        }
    }

    pub fn severity(self, severity: Severity) -> Self {
        Self { severity, ..self }
    }

    pub fn device(self, device_id: &str) -> Self {
        Self { device_id: Some(device_id.into()), ..self }
    }

    pub fn details(self, details: Value) -> Self {
        Self { details, ..self }
    }
}

#[derive(Clone, Debug)]
pub struct User {
    pub username: String,
    pub role: Role,
}

fn new_id(prefix: &str) -> String {
    format!("{prefix}-{}", hex::encode(rand::random::<[u8; 6]>()))
}
