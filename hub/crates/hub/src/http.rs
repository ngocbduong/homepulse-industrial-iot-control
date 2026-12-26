//! The API and the realtime stream for people, and the web clients themselves, all on one origin.
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use axum::body::Bytes;
use axum::extract::ws::{CloseFrame, Message, WebSocket, WebSocketUpgrade};
use axum::extract::{ConnectInfo, FromRequest, Path, Query, Request, State};
use axum::http::{HeaderMap, HeaderValue, StatusCode, header};
use axum::middleware::Next;
use axum::response::{IntoResponse, Response};
use axum::routing::{delete, get, post};
use axum::{Json, Router};
use chrono::TimeDelta;
use serde::Deserialize;
use serde::de::DeserializeOwned;
use serde_json::{Value, json};
use tokio::sync::broadcast;

use crate::auth::{self, Allowed, CommandSend, DrillRun, LoginLimiter, MaintenanceRun, StateRead, UserManage};
use crate::automation::{self, Hub};
use crate::clock::{self, iso};
use crate::demo;
use crate::error::{Error, Result};
use crate::model::{
    BACKUP_SENSOR, Command, CommandName, Device, DeviceKind, Event, MAX_LEVEL, Role, SENSOR, Severity, User,
};
use crate::mqtt::Link;
use crate::policy::{Permission, allows, permissions_of};
use crate::security::SecurityMonitor;
use crate::services;

/// A client that falls this many messages behind is disconnected; it reconnects and reads the current state again.
pub const REALTIME_BACKLOG: usize = 200;
const REALTIME_PING: Duration = Duration::from_secs(20);
const BODY_LIMIT: usize = 64 * 1024;

pub struct App {
    pub hub: Arc<Hub>,
    pub link: Arc<Link>,
    pub demo: demo::Runner,
    pub security: SecurityMonitor,
    pub limiter: LoginLimiter,
    pub realtime: broadcast::Sender<Arc<str>>,
    pub cookie_secure: bool,
    pub offline_after_s: i64,
}

type Shared = State<Arc<App>>;

/// The database and password hashing block, so they never run on the threads that serve the network.
pub async fn blocking<T: Send + 'static>(
    app: &Arc<App>,
    work: impl FnOnce(&App) -> Result<T> + Send + 'static,
) -> Result<T> {
    let app = app.clone();
    let done = tokio::task::spawn_blocking(move || work(&app)).await;
    done.unwrap_or_else(|panic| Err(Error::Internal(format!("a request failed: {panic}"))))
}

/// A JSON body. Anything else is a 422 with a reason in the same shape as every other refusal.
struct Body<T>(T);

impl<T: DeserializeOwned> FromRequest<Arc<App>> for Body<T> {
    type Rejection = Error;

    async fn from_request(request: Request, app: &Arc<App>) -> Result<Self> {
        let bytes =
            Bytes::from_request(request, app).await.map_err(|error| Error::InvalidMessage(error.to_string()))?;
        Ok(Self(serde_json::from_slice(&bytes)?))
    }
}

/// Query parameters, refused the same way.
struct Params<T>(T);

impl<T: DeserializeOwned> axum::extract::FromRequestParts<Arc<App>> for Params<T> {
    type Rejection = Error;

    async fn from_request_parts(parts: &mut axum::http::request::Parts, _: &Arc<App>) -> Result<Self> {
        let query = Query::try_from_uri(&parts.uri).map_err(|error| Error::InvalidMessage(error.body_text()))?;
        Ok(Self(query.0))
    }
}

pub fn router(app: Arc<App>, frontend: &str) -> Router {
    let api = Router::new()
        .route("/health", get(health))
        .route("/api/auth/login", post(login))
        .route("/api/auth/logout", post(logout))
        .route("/api/auth/me", get(me))
        .route("/api/users", post(create_user))
        .route("/api/devices", get(list_devices))
        .route("/api/devices/{id}/telemetry", get(telemetry_history))
        .route("/api/devices/{id}/commands", post(send_command))
        .route("/api/devices/{id}/automation-override", delete(resume_automation))
        .route("/api/events", get(list_events))
        .route("/api/overview", get(overview))
        .route("/api/automations", get(list_automations))
        .route("/api/automations/evaluate", post(run_automations))
        .route("/api/maintenance/offline-scan", post(offline_scan))
        .route("/api/demo", get(demo_catalogue).delete(demo_stop))
        .route("/api/demo/faults/{kind}", post(demo_fault))
        .route("/api/demo/{scenario}", post(demo_start))
        .route("/api/security/posture", get(security_posture))
        .route("/api/security/drills/mqtt-anonymous", post(drill_mqtt_anonymous))
        .route("/api/security/drills/setpoint-tamper", post(drill_setpoint_tamper))
        .route("/ws", get(realtime));
    #[cfg(feature = "testkit")]
    let api = api.route("/testkit", post(crate::testkit::operate));
    api.fallback_service(tower_http::services::ServeDir::new(frontend))
        .layer(axum::extract::DefaultBodyLimit::max(BODY_LIMIT))
        .layer(axum::middleware::from_fn(security_headers))
        .with_state(app)
}

async fn security_headers(request: Request, next: Next) -> Response {
    let is_api = request.uri().path().starts_with("/api/");
    let host = request.headers().get(header::HOST).and_then(|host| host.to_str().ok()).unwrap_or_default();
    let host_is_plain = !host.is_empty() && host.bytes().all(|b| b.is_ascii_alphanumeric() || b".:-[]".contains(&b));
    let realtime = if host_is_plain { format!(" ws://{host} wss://{host}") } else { String::new() };
    let policy = format!(
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; \
         connect-src 'self'{realtime}"
    );
    let mut response = next.run(request).await;
    let headers = response.headers_mut();
    if let Ok(policy) = HeaderValue::from_str(&policy) {
        headers.insert(header::CONTENT_SECURITY_POLICY, policy);
    }
    headers.insert(header::X_CONTENT_TYPE_OPTIONS, HeaderValue::from_static("nosniff"));
    headers.insert(header::REFERRER_POLICY, HeaderValue::from_static("no-referrer"));
    if is_api {
        headers.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    }
    response
}

async fn health() -> Json<Value> {
    Json(json!({ "status": "ok", "service": "homepulse-control-plane", "version": env!("CARGO_PKG_VERSION") }))
}

// ---- accounts --------------------------------------------------------------------------------------------------------
fn describe(user: &User) -> Value {
    json!({ "username": user.username, "role": user.role, "permissions": permissions_of(user.role) })
}

#[derive(Deserialize)]
struct Credentials {
    username: String,
    password: String,
}

async fn login(
    State(app): Shared,
    ConnectInfo(client): ConnectInfo<SocketAddr>,
    Body(credentials): Body<Credentials>,
) -> Result<Response> {
    let (cookie, user) = blocking(&app, move |app| {
        let Credentials { username, password } = credentials;
        if !(1..=64).contains(&username.chars().count()) || !(1..=256).contains(&password.chars().count()) {
            return Err(Error::InvalidMessage("username or password is empty or too long".into()));
        }
        let (store, address) = (&app.hub.store, client.ip().to_string());
        if app.limiter.blocked(&address, &username) {
            let detail = "too many failed attempts; wait a few minutes";
            return Err(Error::Http(StatusCode::TOO_MANY_REQUESTS, detail));
        }
        if !auth::verify_password(&password, store.password_hash(&username)?.as_deref())? {
            app.limiter.record_failure(&address, &username);
            store.add_event(
                &Event::new("security_login_failed", "Failed login attempt")
                    .severity(Severity::Warning)
                    .details(json!({ "username": username, "address": address })),
            )?;
            return Err(Error::Http(StatusCode::UNAUTHORIZED, "wrong username or password"));
        }
        app.limiter.reset(&address, &username);
        let cookie = auth::create_session(store, &username, app.cookie_secure)?;
        let mut headers = HeaderMap::new();
        let value = HeaderValue::from_str(&cookie).map_err(|error| Error::Internal(error.to_string()))?;
        headers.insert(header::COOKIE, value.clone());
        let user = auth::user_of(store, &headers)?.ok_or(Error::Internal("the new session is missing".into()))?;
        Ok((value, user))
    })
    .await?;
    Ok(([(header::SET_COOKIE, cookie)], Json(describe(&user))).into_response())
}

async fn logout(State(app): Shared, headers: HeaderMap) -> Result<Response> {
    let cookie = blocking(&app, move |app| auth::end_session(&app.hub.store, &headers)).await?;
    Ok((StatusCode::NO_CONTENT, [(header::SET_COOKIE, cookie)]).into_response())
}

async fn me(Allowed { user, .. }: Allowed<StateRead>) -> Json<Value> {
    Json(describe(&user))
}

#[derive(Deserialize)]
struct NewUser {
    username: String,
    password: String,
    role: Role,
}

async fn create_user(
    State(app): Shared,
    Allowed { user: owner, .. }: Allowed<UserManage>,
    Body(new): Body<NewUser>,
) -> Result<Response> {
    let created = blocking(&app, move |app| {
        auth::check_new_user(&new.username, &new.password)?;
        let store = &app.hub.store;
        if !store.add_user(&new.username, &auth::hash_password(&new.password)?, new.role)? {
            return Err(Error::Http(StatusCode::CONFLICT, "username already exists"));
        }
        let message = format!("Account {} ({}) created", new.username, new.role.as_str());
        store.add_event(&Event::new("user_created", message).details(json!({ "by": owner.username })))?;
        Ok(json!({ "username": new.username, "role": new.role }))
    });
    Ok((StatusCode::CREATED, Json(created.await?)).into_response())
}

// ---- read ------------------------------------------------------------------------------------------------------------
async fn list_devices(State(app): Shared, _: Allowed<StateRead>) -> Result<Json<Vec<Device>>> {
    blocking(&app, |app| app.hub.store.devices()).await.map(Json)
}

async fn telemetry_history(
    State(app): Shared,
    _: Allowed<StateRead>,
    Path(id): Path<String>,
) -> Result<Json<Vec<Value>>> {
    blocking(&app, move |app| {
        app.hub.store.device(&id)?.ok_or(Error::UnknownDevice)?;
        app.hub.store.recent_reports(&id)
    })
    .await
    .map(Json)
}

#[derive(Deserialize)]
struct Limit {
    limit: Option<u32>,
}

async fn list_events(
    State(app): Shared,
    _: Allowed<StateRead>,
    Params(Limit { limit }): Params<Limit>,
) -> Result<Json<Vec<Event>>> {
    let limit = limit.unwrap_or(30);
    if !(1..=100).contains(&limit) {
        return Err(Error::InvalidMessage("limit must be 1 to 100".into()));
    }
    blocking(&app, move |app| app.hub.store.events(limit)).await.map(Json)
}

async fn list_automations(State(app): Shared, _: Allowed<StateRead>) -> Json<Value> {
    Json(automation::describe(&app.hub.real_timing, app.offline_after_s))
}

async fn overview(State(app): Shared, Allowed { user, .. }: Allowed<StateRead>) -> Result<Json<Value>> {
    blocking(&app, move |app| {
        let (store, devices, home) = (&app.hub.store, app.hub.store.devices()?, app.hub.store.home()?);
        let (source, dwell_s) = {
            let live = app.hub.live();
            (live.source.device_id(), live.timing.dwell_s)
        };
        let online = || devices.iter().filter(|device| device.online);
        Ok(json!({
            "me": describe(&user),
            "home": { "state": home.state.as_str(), "since": home.since.map(iso), "dwellSeconds": dwell_s },
            "automationOverrides": store.overrides()?,
            // Which sensor the automation is reading right now, so every client shows the same room it acts on.
            "roomSensorId": source.filter(|id| [SENSOR, BACKUP_SENSOR].contains(id)).unwrap_or(SENSOR),
            "devices": devices,
            "events": store.events(40)?,
            "pendingCommands": store.pending_commands()?,
            "metrics": {
                "onlineDevices": online().count(),
                "totalDevices": devices.len(),
                "totalPowerW": demo::two_decimals(online().map(|device| device.state.power_w).sum()),
                "alerts24h": store.count_alerts_since(clock::now() - TimeDelta::hours(24))?,
            },
        }))
    })
    .await
    .map(Json)
}

async fn security_posture(State(app): Shared, _: Allowed<StateRead>) -> Json<Value> {
    Json(app.security.posture(app.cookie_secure))
}

// ---- act -------------------------------------------------------------------------------------------------------------
#[derive(Deserialize)]
struct CommandRequest {
    command: CommandName,
    level: Option<u8>,
    // No `actor` here on purpose: who issued a command comes from the login session, never from the request body.
}

async fn send_command(
    State(app): Shared,
    Allowed { user, .. }: Allowed<CommandSend>,
    Path(id): Path<String>,
    Body(CommandRequest { command, level }): Body<CommandRequest>,
) -> Result<(StatusCode, Json<Command>)> {
    if level.is_some_and(|level| level > MAX_LEVEL) {
        return Err(Error::InvalidMessage(format!("level must be 0 to {MAX_LEVEL}")));
    }
    let may_clear_fault = allows(user.role, Permission::FaultReset);
    let stored = blocking(&app, move |app| {
        services::request_command(&app.hub, &id, command, level, &user.username, may_clear_fault)
    });
    Ok((StatusCode::ACCEPTED, Json(stored.await?)))
}

/// The user changes their mind: let automation manage this device again without waiting until they leave.
async fn resume_automation(
    State(app): Shared,
    Allowed { user, .. }: Allowed<CommandSend>,
    Path(id): Path<String>,
) -> Result<StatusCode> {
    blocking(&app, move |app| {
        if app.hub.store.clear_override(&id)? {
            let details = json!({ "mode": null, "by": user.username });
            let event = Event::new("automation_override", "Automation resumed for this device");
            app.hub.store.add_event(&event.device(&id).details(details))?;
        }
        Ok(StatusCode::NO_CONTENT)
    })
    .await
}

async fn run_automations(State(app): Shared, _: Allowed<MaintenanceRun>) -> Result<Json<Value>> {
    blocking(&app, |app| Ok(json!({ "commands": automation::run(&app.hub)? }))).await.map(Json)
}

#[derive(Deserialize)]
struct Window {
    seconds: Option<i64>,
}

async fn offline_scan(
    State(app): Shared,
    _: Allowed<MaintenanceRun>,
    Params(Window { seconds }): Params<Window>,
) -> Result<Json<Value>> {
    let seconds = seconds.unwrap_or(app.offline_after_s);
    if !(10..=86_400).contains(&seconds) {
        return Err(Error::InvalidMessage("seconds must be 10 to 86400".into()));
    }
    let scan = blocking(&app, move |app| services::scan_offline_devices(&app.hub, seconds));
    Ok(Json(json!({ "offlineDevices": scan.await? })))
}

// ---- demo and drills -------------------------------------------------------------------------------------------------
async fn demo_catalogue(State(app): Shared, _: Allowed<StateRead>) -> Json<Value> {
    Json(app.demo.catalogue())
}

async fn demo_start(
    State(app): Shared,
    Allowed { user, .. }: Allowed<CommandSend>,
    Path(scenario): Path<String>,
) -> Result<(StatusCode, Json<Value>)> {
    let started = blocking(&app, move |app| app.demo.start(&scenario, &user.username, 1.0));
    Ok((StatusCode::ACCEPTED, Json(started.await?)))
}

async fn demo_stop(State(app): Shared, _: Allowed<CommandSend>) -> Result<StatusCode> {
    blocking(&app, |app| {
        app.demo.stop();
        Ok(StatusCode::NO_CONTENT)
    })
    .await
}

async fn demo_fault(
    State(app): Shared,
    _: Allowed<DrillRun>,
    Path(kind): Path<String>,
) -> Result<(StatusCode, Json<Value>)> {
    demo::inject_fault(&kind, &app.link)?;
    Ok((StatusCode::ACCEPTED, Json(json!({ "injected": kind }))))
}

async fn drill_mqtt_anonymous(State(app): Shared, Allowed { user, .. }: Allowed<DrillRun>) -> Result<Json<Value>> {
    let probe = app.security.probe_anonymous().await;
    blocking(&app, move |app| app.security.record_anonymous(&app.hub.store, &user.username, probe)).await.map(Json)
}

async fn drill_setpoint_tamper(State(app): Shared, Allowed { user, .. }: Allowed<DrillRun>) -> Result<Json<Value>> {
    let devices = blocking(&app, |app| app.hub.store.devices()).await?;
    let fan = devices.into_iter().find(|device| device.kind == DeviceKind::Fan);
    let fan = fan.ok_or(Error::Http(StatusCode::NOT_FOUND, "no fan device to test against"))?.id;
    let probe = app.security.probe_setpoint(&fan).await;
    blocking(&app, move |app| app.security.record_setpoint(&app.hub.store, &user.username, &fan, probe)).await.map(Json)
}

// ---- realtime --------------------------------------------------------------------------------------------------------
/// Browsers attach cookies to cross-site WebSocket handshakes, so the Origin must match our own host.
fn same_origin(headers: &HeaderMap) -> bool {
    let Some(origin) = headers.get(header::ORIGIN) else { return true }; // not a browser
    let origin = origin.to_str().ok().and_then(|origin| origin.split_once("://")).map(|(_, host)| host);
    origin.is_some() && origin == headers.get(header::HOST).and_then(|host| host.to_str().ok())
}

async fn realtime(State(app): Shared, headers: HeaderMap, upgrade: WebSocketUpgrade) -> Result<Response> {
    if !same_origin(&headers) {
        return Err(Error::NotAllowed("this page belongs to another site".into()));
    }
    Ok(upgrade.on_upgrade(move |socket| async move {
        // The peer going away is the normal end of a stream, not an error.
        let _ = stream(&app, headers, socket).await;
    }))
}

async fn viewer(app: &Arc<App>, headers: &HeaderMap) -> Option<User> {
    let headers = headers.clone();
    let user = blocking(app, move |app| auth::user_of(&app.hub.store, &headers)).await.ok()??;
    allows(user.role, Permission::StateRead).then_some(user)
}

async fn stream(app: &Arc<App>, headers: HeaderMap, mut socket: WebSocket) -> std::result::Result<(), axum::Error> {
    // The connection is accepted before it is refused: a refusal during the handshake reaches a browser as a plain
    // connection failure (1006), and the page would keep reconnecting instead of showing the login form.
    let login_required = || Message::Close(Some(CloseFrame { code: 4401, reason: "login required".into() }));
    let mut changes = app.realtime.subscribe();
    let Some(user) = viewer(app, &headers).await else { return socket.send(login_required()).await };
    let hello = json!({ "type": "hello", "user": user.username, "role": user.role }).to_string();
    socket.send(Message::Text(hello.into())).await?;
    let mut ping = tokio::time::interval_at(tokio::time::Instant::now() + REALTIME_PING, REALTIME_PING);
    loop {
        tokio::select! {
            change = changes.recv() => match change {
                Ok(change) => socket.send(Message::Text(change.as_ref().into())).await?,
                Err(_) => return socket.send(Message::Close(None)).await, // too far behind
            },
            _ = ping.tick() => {
                if viewer(app, &headers).await.is_none() {
                    return socket.send(login_required()).await; // logged out or expired in the meantime
                }
                socket.send(Message::Text(r#"{"type":"ping"}"#.into())).await?;
            }
            // The stream is one-way; reading only answers protocol pings and detects the disconnect.
            incoming = socket.recv() => match incoming {
                Some(Ok(Message::Close(_))) | None => return Ok(()),
                Some(message) => { message?; }
            },
        }
    }
}
