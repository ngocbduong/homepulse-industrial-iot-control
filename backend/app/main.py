from __future__ import annotations

import asyncio
import mimetypes
import os
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

from fastapi.responses import JSONResponse

from .adapters import http_auth as auth
from .adapters.mqtt import MqttAdapter
from .adapters.realtime import Broadcaster
from .adapters.security import SecurityMonitor, hub_tls_files
from .adapters.sqlite_store import Store
from .application import automation, demo
from .application.services import (evaluate_automations, expire_commands, purge_old_telemetry, request_command,
                                   scan_offline_devices)
from .domain import clock, errors, rules
from .domain.models import CommandIn, Event, LoginIn, User, UserIn
from .domain.policy import allows, permissions_of

DATABASE_PATH = os.getenv("HOMEPULSE_DB", "data/homepulse.db")
OFFLINE_AFTER_S = 120
OFFLINE_SCAN_EVERY_S = 15
PURGE_EVERY_S = 3600

store = Store(DATABASE_PATH)
broadcaster = Broadcaster()
security = SecurityMonitor(store)
login_limiter = auth.LoginLimiter()
mqtt = MqttAdapter(store, os.getenv("HOMEPULSE_MQTT_HOST"), int(os.getenv("HOMEPULSE_MQTT_PORT", "1883")), hub_tls_files())


def _fan_out(message: dict) -> None:
    """Every change in the store goes to the browsers, and new commands go straight to the devices."""
    broadcaster.publish(message)
    mqtt.on_store_change(message)


store.on_change = _fan_out
demo_runner = demo.DemoRunner(store, broadcaster.publish)
auth.bootstrap_owner(store)
# The hub has just started, perhaps after a power cut. Who is home is not remembered: it is sensed again.
automation.reset_home(store)
store.add_event(Event(type="hub_started", message="Hub started: the home is treated as empty until the sensor says otherwise"))


async def _purge_watch() -> None:
    while True:
        try:
            deleted = await asyncio.to_thread(purge_old_telemetry, store)
            if deleted:
                print(f"[homepulse] removed {deleted} old telemetry reports", flush=True)
        except Exception as error:  # noqa: BLE001 - the next pass retries
            print(f"[homepulse] telemetry clean-up failed: {error!r}", flush=True)
        await asyncio.sleep(PURGE_EVERY_S)


async def _offline_watch() -> None:
    tick = 0
    while True:
        await asyncio.sleep(1)
        tick += 1
        with suppress(Exception):  # a failed pass must not kill the watcher; the next tick retries
            await asyncio.to_thread(expire_commands, store)
        if tick % OFFLINE_SCAN_EVERY_S:
            continue
        with suppress(Exception):
            await asyncio.to_thread(scan_offline_devices, store, OFFLINE_AFTER_S)
            # Time alone changes the picture (dwell elapsed, nobody sensed any more), so automation also runs here.
            await asyncio.to_thread(automation.run, store)


@asynccontextmanager
async def lifespan(_: FastAPI):
    broadcaster.bind(asyncio.get_running_loop())
    mqtt.start()
    watchers = [asyncio.create_task(_offline_watch()), asyncio.create_task(_purge_watch())]
    yield
    for watcher in watchers:
        watcher.cancel()
    mqtt.stop()
    demo_runner.stop()
    broadcaster.bind(None)
    store.close()


app = FastAPI(title="HomePulse IoT Control Hub", version="0.4.0", lifespan=lifespan)
app.state.store = store
app.state.security = security

read_state = Depends(auth.require("state.read"))
send_command_permission = Depends(auth.require("command.send"))
run_maintenance = Depends(auth.require("maintenance.run"))
manage_users = Depends(auth.require("user.manage"))
run_drill = Depends(auth.require("drill.run"))

# The one place that says what each domain error means over HTTP.
ERROR_STATUS: dict[type[errors.DomainError], int] = {
    errors.UnknownDevice: 404, errors.UnknownCommand: 404,
    errors.InvalidReading: 422, errors.InvalidMessage: 422, errors.UnsupportedCommand: 422,
    errors.DuplicateTelemetry: 409, errors.CommandNotPending: 409, errors.DeviceOffline: 409,
    errors.AnswerFromWrongDevice: 403, errors.NotAllowed: 403,
}


@app.exception_handler(errors.DomainError)
async def domain_error(_: Request, error: errors.DomainError) -> JSONResponse:
    return JSONResponse(status_code=ERROR_STATUS.get(type(error), 400), content={"detail": str(error)})



def _is_encrypted(request: Request) -> bool:
    return request.url.scheme == "https" or os.getenv("HOMEPULSE_COOKIE_SECURE") == "1"


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    host = request.headers.get("host", "")
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        f"connect-src 'self' ws://{host} wss://{host}"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "homepulse-control-plane", "version": app.version}


# ---- accounts --------------------------------------------------------------------------------------------
def _me(user: User) -> dict:
    return {"username": user.username, "role": user.role, "permissions": permissions_of(user.role)}


@app.post("/api/auth/login")
def login(credentials: LoginIn, request: Request, response: Response):
    address = request.client.host if request.client else "unknown"
    if login_limiter.blocked(address, credentials.username):
        raise HTTPException(status_code=429, detail="too many failed attempts; wait a few minutes")
    if not auth.verify_password(credentials.password, store.get_password_hash(credentials.username)):
        login_limiter.record_failure(address, credentials.username)
        security.login_failed(credentials.username, address)
        raise HTTPException(status_code=401, detail="wrong username or password")
    login_limiter.reset(address, credentials.username)
    token = auth.create_session(store, credentials.username)
    response.set_cookie(auth.SESSION_COOKIE, token, max_age=int(auth.SESSION_TTL.total_seconds()),
                        httponly=True, samesite="strict", secure=_is_encrypted(request), path="/")
    user = auth.user_from_cookie(store, token)
    assert user is not None
    return _me(user)


@app.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    token = request.cookies.get(auth.SESSION_COOKIE)
    if token:
        store.delete_session(auth.token_hash(token))
    response.delete_cookie(auth.SESSION_COOKIE, path="/")


@app.get("/api/auth/me")
def me(user: User = read_state):
    return _me(user)


@app.post("/api/users", status_code=201)
def create_user(new_user: UserIn, owner: User = manage_users):
    if not store.add_user(new_user.username, auth.hash_password(new_user.password), new_user.role):
        raise HTTPException(status_code=409, detail="username already exists")
    store.add_event(Event(type="user_created", message=f"Account {new_user.username} ({new_user.role}) created",
                          details={"by": owner.username}))
    return {"username": new_user.username, "role": new_user.role}


# ---- user plane: read ------------------------------------------------------------------------------------
@app.get("/api/devices")
def list_devices(_: User = read_state):
    return store.list_devices()


@app.get("/api/devices/{device_id}/telemetry")
def telemetry_history(device_id: str, _: User = read_state):
    if store.get_device(device_id) is None:
        raise HTTPException(status_code=404, detail="unknown device")
    return store.recent_telemetry(device_id)


@app.get("/api/events")
def list_events(limit: int = Query(30, ge=1, le=100), _: User = read_state):
    return store.list_events(limit)


@app.get("/api/automations")
def list_automations(_: User = read_state):
    # Generated from the constants the code actually uses, so the UI cannot drift from the behaviour.
    return rules.describe() + [
        {"id": "AUTO-03", "trigger": f"No telemetry from a device for {OFFLINE_AFTER_S} s",
         "action": "Mark it offline and raise an alert"},
    ]


@app.get("/api/overview")
def overview(user: User = read_state):
    devices = store.list_devices()
    day_ago = (clock.now() - timedelta(hours=24)).isoformat()
    home_state, home_since, _ = store.get_home()
    return {
        "me": _me(user),
        "home": {"state": home_state, "since": home_since, "dwellSeconds": rules.timing.dwell_s},
        "automationOverrides": store.list_overrides(),
        # Which sensor the automation is reading right now, so every client shows the same room it acts on.
        "roomSensorId": store.sensing_source if store.sensing_source in (rules.SENSOR_ID, rules.BACKUP_SENSOR_ID)
                        else rules.SENSOR_ID,
        "devices": devices,
        "events": store.list_events(40),
        "pendingCommands": store.list_all_pending_commands(),
        "metrics": {
            "onlineDevices": sum(1 for device in devices if device.online),
            "totalDevices": len(devices),
            "totalPowerW": round(sum(device.state.power_w for device in devices if device.online), 2),
            "alerts24h": store.count_alerts_since(day_ago),
        },
    }


@app.get("/api/security/posture")
def security_posture(request: Request, _: User = read_state):
    return security.posture(_is_encrypted(request))


# ---- user plane: act -------------------------------------------------------------------------------------
@app.post("/api/devices/{device_id}/commands", status_code=202)
def send_command(device_id: str, command: CommandIn, user: User = send_command_permission):
    return request_command(store, device_id, command.command, command.level, user.username,
                           may_clear_fault=allows(user.role, "fault.reset"))


@app.delete("/api/devices/{device_id}/automation-override", status_code=204)
def resume_automation(device_id: str, user: User = send_command_permission) -> None:
    """The user changes their mind: let automation manage this device again without waiting until they leave."""
    if store.clear_override(device_id):
        store.add_event(Event(type="automation_override", device_id=device_id,
                              message="Automation resumed for this device", details={"mode": None, "by": user.username}))


@app.get("/api/demo")
def demo_catalogue(_: User = read_state):
    return {"scenarios": demo_runner.catalogue(), "status": demo_runner.status, "timeScale": demo.TIME_SCALE,
            "faults": [{"id": fault_id, **fault} for fault_id, fault in demo.FAULTS.items()]}


@app.post("/api/demo/faults/{kind}", status_code=202)
def demo_fault(kind: str, _: User = run_drill):
    if kind not in demo.FAULTS:
        raise HTTPException(status_code=404, detail="unknown fault")
    try:
        demo.inject_fault(kind, mqtt.send_to_simulator)
    except LookupError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return {"injected": kind}


@app.post("/api/demo/{scenario_id}", status_code=202)
def demo_start(scenario_id: str, user: User = send_command_permission):
    if scenario_id not in demo.SCENARIOS:
        raise HTTPException(status_code=404, detail="unknown scenario")
    return demo_runner.start(scenario_id, user.username)


@app.delete("/api/demo", status_code=204)
def demo_stop(_: User = send_command_permission) -> None:
    demo_runner.stop()


@app.post("/api/automations/evaluate")
def run_automations(_: User = run_maintenance):
    return {"commands": evaluate_automations(store)}


@app.post("/api/maintenance/offline-scan")
def offline_scan(seconds: int = Query(OFFLINE_AFTER_S, ge=10, le=86_400), _: User = run_maintenance):
    return {"offlineDevices": scan_offline_devices(store, seconds)}


@app.post("/api/security/drills/mqtt-anonymous")
def drill_mqtt_anonymous(user: User = run_drill):
    return security.run_mqtt_probe(user.username)


@app.post("/api/security/drills/setpoint-tamper")
def drill_setpoint_tamper(user: User = run_drill):
    fan = next((device for device in store.list_devices() if device.kind.value == "fan"), None)
    if fan is None:
        raise HTTPException(status_code=404, detail="no fan device to test against")
    return security.run_setpoint_probe(user.username, fan.id)


# ---- realtime --------------------------------------------------------------------------------------------
@app.websocket("/ws")
async def realtime(websocket: WebSocket) -> None:
    # Browsers attach cookies to cross-site WebSocket handshakes, so the Origin must match our own host.
    origin = websocket.headers.get("origin")
    if origin is not None and urlparse(origin).netloc != websocket.headers.get("host"):
        await websocket.close(code=4403)
        return
    user = auth.user_from_cookie(store, websocket.cookies.get(auth.SESSION_COOKIE))
    if user is None or not allows(user.role, "state.read"):
        # Accept first: closing during the handshake reaches a browser as a plain connection failure (1006), and the
        # page would keep reconnecting instead of showing the login form.
        await websocket.accept()
        await websocket.close(code=4401)
        return
    await websocket.accept()
    queue = broadcaster.subscribe()

    async def drain_client() -> None:  # the stream is one-way; reading only detects the disconnect
        while True:
            await websocket.receive_text()

    reader = asyncio.create_task(drain_client())
    try:
        await websocket.send_json({"type": "hello", "user": user.username, "role": user.role})
        while broadcaster.is_subscribed(queue) and not reader.done():
            try:
                message = await asyncio.wait_for(queue.get(), timeout=20.0)
            except asyncio.TimeoutError:
                message = {"type": "ping"}
            await websocket.send_json(message)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        reader.cancel()
        broadcaster.unsubscribe(queue)
        with suppress(Exception):
            await websocket.close()


# ---- web clients (dashboard / mobile PWA / 3D view), served from the same origin as the API ---------------
# Windows can map .js to text/plain through the registry, which makes browsers refuse ES modules.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("application/manifest+json", ".webmanifest")
_frontend = Path(os.getenv("HOMEPULSE_FRONTEND", Path(__file__).resolve().parents[2] / "frontend"))
if _frontend.is_dir():
    app.mount("/", StaticFiles(directory=_frontend, html=True), name="frontend")
