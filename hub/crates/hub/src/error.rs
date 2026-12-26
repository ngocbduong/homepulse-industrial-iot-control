//! Everything that can go wrong, and the one place that says what each of them means over HTTP.
use axum::Json;
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use serde_json::json;

#[derive(Debug)]
pub enum Error {
    UnknownDevice,
    UnknownCommand,
    InvalidReading(&'static str),
    InvalidMessage(String),
    Unsupported(&'static str),
    DuplicateTelemetry,
    CommandNotPending,
    DeviceOffline,
    AnswerFromWrongDevice,
    NotAllowed(String),
    /// The caller's request, not the home: login, unknown names, a missing broker.
    Http(StatusCode, &'static str),
    /// The hub's own fault. The text goes to the log, never to the caller.
    Internal(String),
}

pub type Result<T> = std::result::Result<T, Error>;

impl Error {
    pub fn status(&self) -> StatusCode {
        match self {
            Self::UnknownDevice | Self::UnknownCommand => StatusCode::NOT_FOUND,
            Self::InvalidReading(_) | Self::InvalidMessage(_) | Self::Unsupported(_) => {
                StatusCode::UNPROCESSABLE_ENTITY
            }
            Self::DuplicateTelemetry | Self::CommandNotPending | Self::DeviceOffline => StatusCode::CONFLICT,
            Self::AnswerFromWrongDevice | Self::NotAllowed(_) => StatusCode::FORBIDDEN,
            Self::Http(status, _) => *status,
            Self::Internal(_) => StatusCode::INTERNAL_SERVER_ERROR,
        }
    }

    /// Normal with at-least-once delivery, so not worth a line in the log.
    pub fn is_redelivery(&self) -> bool {
        matches!(self, Self::DuplicateTelemetry | Self::CommandNotPending)
    }
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::UnknownDevice => "unknown device",
            Self::UnknownCommand => "unknown command",
            Self::DuplicateTelemetry => "duplicate telemetry sequence",
            Self::CommandNotPending => "command is no longer pending",
            Self::DeviceOffline => "the device is offline; try again when it is back",
            Self::AnswerFromWrongDevice => "this command was sent to a different device",
            Self::InvalidReading(text) | Self::Unsupported(text) | Self::Http(_, text) => text,
            Self::InvalidMessage(text) | Self::NotAllowed(text) | Self::Internal(text) => text,
        })
    }
}

impl From<rusqlite::Error> for Error {
    fn from(error: rusqlite::Error) -> Self {
        Self::Internal(format!("storage: {error}"))
    }
}

impl From<serde_json::Error> for Error {
    fn from(error: serde_json::Error) -> Self {
        Self::InvalidMessage(error.to_string())
    }
}

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        let detail = if let Self::Internal(text) = &self {
            println!("[http] internal error: {text}");
            "internal error".to_owned()
        } else {
            self.to_string()
        };
        (self.status(), Json(json!({ "detail": detail }))).into_response()
    }
}
