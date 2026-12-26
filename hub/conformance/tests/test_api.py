from __future__ import annotations

import atexit
import importlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qsl

import pytest
from starlette.testclient import TestClient

OWNER_PASSWORD = "owner-test-password"
# Marks a call as "this is what a device sends". Devices do not speak HTTP any more: such calls are replayed
# through the MQTT adapter's handle(topic, payload), the same entry point real messages use. The REST-shaped
# paths are only the notation these tests were first written in.
GW = {"X-Device-Link": "mqtt"}


class Replayed:
    def __init__(self, status_code: int, body) -> None:
        self.status_code, self._body, self.text = status_code, body, json.dumps(body)

    def json(self):
        return self._body


def _through_the_adapter(method: str, url: str, body) -> Replayed:
    import app.main as main

    path, _, query = url.partition("?")
    params = dict(parse_qsl(query))
    dump = lambda commands: [c.model_dump(mode="json") for c in commands]  # noqa: E731

    def answer(result, status: int, content) -> Replayed:
        if result.ok:
            return Replayed(status, content(result))
        return Replayed(main.ERROR_STATUS.get(type(result.error), 400), {"detail": str(result.error)})

    if path == "/api/telemetry":
        device = (body or {}).get("deviceId", "unknown")
        result = main.mqtt.handle(f"homepulse/devices/{device}/telemetry", json.dumps(body).encode())
        return answer(result, 202, lambda r: {"status": "accepted", "events": [], "automationCommands": dump(r.commands)})
    if match := re.fullmatch(r"/api/commands/([^/]+)/acknowledge", path):
        command = main.store.get_command(match[1])
        device = params.get("device_id") or (command.device_id if command else "unknown-device")
        result = main.mqtt.handle(f"homepulse/devices/{device}/ack", json.dumps({"commandId": match[1], **body}).encode())
        return answer(result, 200, lambda r: {"commandId": match[1], "automationCommands": dump(r.commands),
                                              "status": "acknowledged" if body.get("accepted") else "rejected"})
    if match := re.fullmatch(r"/api/devices/([^/]+)/status", path):
        return answer(main.mqtt.handle(f"homepulse/devices/{match[1]}/status", json.dumps(body).encode()), 204, lambda r: None)
    if path == "/api/internal/commands/pending":
        return Replayed(200, dump(main.mqtt.pending_commands()))
    if match := re.fullmatch(r"/api/devices/([^/]+)/commands/pending", path):
        if main.store.get_device(match[1]) is None:
            return Replayed(404, {"detail": "unknown device"})
        return Replayed(200, dump(c for c in main.mqtt.pending_commands() if c.device_id == match[1]))
    raise AssertionError(f"no device-side replay for {method} {url}")


class Hub(TestClient):
    """A TestClient that also carries device messages into the hub the way the broker would."""

    def post(self, url, *args, headers=None, json=None, **kwargs):  # noqa: A002
        if headers is GW:
            return _through_the_adapter("POST", url, json)
        return super().post(url, *args, headers=headers, json=json, **kwargs)

    def get(self, url, *args, headers=None, **kwargs):
        if headers is GW:
            return _through_the_adapter("GET", url, None)
        return super().get(url, *args, headers=headers, **kwargs)


def fresh_app():
    temp_dir = tempfile.TemporaryDirectory()
    os.environ["HOMEPULSE_DB"] = str(Path(temp_dir.name) / "test.db")
    os.environ["HOMEPULSE_OWNER_PASSWORD"] = OWNER_PASSWORD
    os.environ.pop("HOMEPULSE_MQTT_HOST", None)
    import app.main as main
    from app.domain import clock

    clock.reset()
    main.store.close()   # Windows cannot delete the previous test's folder while its database is open
    importlib.reload(main)
    atexit.register(main.store.close)
    main.app.state.temp_dir = temp_dir  # keep the directory alive as long as the app
    return main.app


def login(client: TestClient, username: str = "owner", password: str = OWNER_PASSWORD) -> None:
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


def fresh_client() -> Hub:
    """A client logged in as the owner."""
    client = Hub(fresh_app())
    login(client)
    # The hub refuses commands for devices it cannot reach, so the actuators report in once first.
    for index, device in enumerate(("fan-livingroom-01", "light-desk-01", "plug-demo-01")):
        report = telemetry(900_000 + index, device=device, on=False, level=0, mode="off")
        assert client.post("/api/telemetry", json=report, headers=GW).status_code == 202
    return client


def add_user(owner: TestClient, username: str, role: str) -> Hub:
    password = f"{username}-password"
    created = owner.post("/api/users", json={"username": username, "password": password, "role": role})
    assert created.status_code == 201, created.text
    client = Hub(owner.app)
    login(client, username, password)
    return client


def telemetry(sequence: int, temperature: float = 27.5, level: int = 1, device: str = "sensor-livingroom-01",
              **state) -> dict:
    return {
        "deviceId": device,
        "sequence": sequence,
        "timestampMs": int(time.time() * 1000),
        "capability": "deviceState",
        "state": {"on": True, "level": level, "temperatureC": temperature, "humidityPct": 60, "powerW": 0, **state},
    }


def ack(client: TestClient, command_id: str, body: dict):
    return client.post(f"/api/commands/{command_id}/acknowledge", json=body, headers=GW)


# ---- behaviour carried over from v0.3 ---------------------------------------------------------------------
def test_health_and_seeded_devices() -> None:
    client = fresh_client()
    assert client.get("/health").json()["status"] == "ok"
    assert len(client.get("/api/devices").json()) == 5


def test_telemetry_duplicate_is_rejected() -> None:
    client = fresh_client()
    report = telemetry(1)
    assert client.post("/api/telemetry", json=report, headers=GW).status_code == 202
    response = client.post("/api/telemetry", json=report, headers=GW)
    assert response.status_code == 409
    assert response.json()["detail"] == "duplicate telemetry sequence"


def test_command_validation() -> None:
    client = fresh_client()
    assert client.post("/api/devices/sensor-livingroom-01/commands", json={"command": "on"}).status_code == 422
    rejected_light = client.post("/api/devices/light-desk-01/commands", json={"command": "setLevel", "level": 2})
    assert rejected_light.status_code == 422
    accepted = client.post("/api/devices/fan-livingroom-01/commands", json={"command": "setLevel", "level": 2})
    assert accepted.status_code == 202
    assert accepted.json()["status"] == "pending"


def test_device_rejection_is_recorded() -> None:
    client = fresh_client()
    command = client.post("/api/devices/light-desk-01/commands", json={"command": "on"}).json()
    pending = client.get("/api/devices/light-desk-01/commands/pending", headers=GW)
    assert [item["id"] for item in pending.json()] == [command["id"]]

    rejected = ack(client, command["id"],
                   {"accepted": False, "reason": "relay_safety_interlock", "state": {"on": False, "powerW": 0}})
    assert rejected.json()["status"] == "rejected"
    assert client.get("/api/devices/light-desk-01/commands/pending", headers=GW).json() == []
    event = client.get("/api/events").json()[0]
    assert event["type"] == "command_rejected"
    assert event["details"]["reason"] == "relay_safety_interlock"


def test_global_dispatcher_lists_only_pending_commands() -> None:
    client = fresh_client()
    light = client.post("/api/devices/light-desk-01/commands", json={"command": "on"}).json()
    plug = client.post("/api/devices/plug-demo-01/commands", json={"command": "on"}).json()
    pending = client.get("/api/internal/commands/pending", headers=GW).json()
    assert {item["id"] for item in pending} == {light["id"], plug["id"]}

    assert ack(client, light["id"], {"accepted": True, "state": {"on": True, "powerW": 7}}).status_code == 200
    remaining = client.get("/api/internal/commands/pending", headers=GW).json()
    assert [item["id"] for item in remaining] == [plug["id"]]


# ---- v0.4: who is allowed to do what -----------------------------------------------------------------------
@pytest.mark.parametrize("method, path", [
    ("get", "/api/devices"), ("get", "/api/overview"), ("get", "/api/events"), ("get", "/api/auth/me"),
    ("get", "/api/security/posture"), ("post", "/api/devices/plug-demo-01/commands"),
    ("post", "/api/automations/evaluate"), ("post", "/api/maintenance/offline-scan"),
    ("post", "/api/users"), ("post", "/api/security/drills/mqtt-anonymous"),
])
def test_user_plane_requires_login(method: str, path: str) -> None:
    client = Hub(fresh_app())
    assert client.request(method, path, json={"command": "on"}).status_code == 401


@pytest.mark.parametrize("method, path", [
    ("post", "/api/telemetry"), ("get", "/api/internal/commands/pending"),
    ("get", "/api/devices/plug-demo-01/commands/pending"), ("post", "/api/commands/cmd-x/acknowledge"),
    ("post", "/api/devices/plug-demo-01/status"),
])
def test_devices_cannot_be_impersonated_over_http_because_that_door_no_longer_exists(method: str, path: str) -> None:
    client = fresh_client()  # even the owner cannot post a device report: there is no such endpoint
    assert client.request(method, path, json={}).status_code in (404, 405)


def test_wrong_password_is_refused_logged_and_rate_limited() -> None:
    client = Hub(fresh_app())
    for _ in range(5):
        assert client.post("/api/auth/login", json={"username": "owner", "password": "nope"}).status_code == 401
    # The sixth attempt is refused even with the right password: the limiter does not reveal which one was close.
    assert client.post("/api/auth/login", json={"username": "owner", "password": OWNER_PASSWORD}).status_code == 429


def test_login_failure_is_an_audit_event_and_unknown_user_looks_the_same() -> None:
    client = Hub(fresh_app())
    known = client.post("/api/auth/login", json={"username": "owner", "password": "nope"})
    unknown = client.post("/api/auth/login", json={"username": "nobody", "password": "nope"})
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    login(client)
    assert sum(event["type"] == "security_login_failed" for event in client.get("/api/events").json()) == 2


def test_session_cookie_is_httponly_and_logout_ends_the_session() -> None:
    client = Hub(fresh_app())
    response = client.post("/api/auth/login", json={"username": "owner", "password": OWNER_PASSWORD})
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401


def test_roles_guest_reads_member_controls_owner_manages() -> None:
    owner = fresh_client()
    guest = add_user(owner, "guest1", "guest")
    member = add_user(owner, "member1", "member")

    assert guest.get("/api/overview").status_code == 200
    assert guest.post("/api/devices/plug-demo-01/commands", json={"command": "on"}).status_code == 403
    assert member.post("/api/devices/plug-demo-01/commands", json={"command": "on"}).status_code == 202
    assert member.post("/api/users", json={"username": "x-user", "password": "0123456789", "role": "guest"}).status_code == 403
    assert member.post("/api/security/drills/mqtt-anonymous").status_code == 403


def test_actor_comes_from_the_session_not_from_the_request_body() -> None:
    client = fresh_client()
    command = client.post("/api/devices/plug-demo-01/commands",
                          json={"command": "on", "actor": "automation"}).json()
    assert command["actor"] == "user"
    assert command["requested_by"] == "owner"


def test_fault_lockout_is_visible_and_reset_follows_the_policy() -> None:
    from app.domain.policy import PERMISSIONS

    owner = fresh_client()
    member = add_user(owner, "member1", "member")
    locked = telemetry(1, device="fan-livingroom-01", level=0, on=False, mode="fault_lockout", fault="over_temperature")
    assert owner.post("/api/telemetry", json=locked, headers=GW).status_code == 202
    fan = next(d for d in owner.get("/api/devices").json() if d["id"] == "fan-livingroom-01")
    assert (fan["state"]["mode"], fan["state"]["fault"]) == ("fault_lockout", "over_temperature")

    expected_for_member = 202 if PERMISSIONS["fault.reset"] in ("member", "guest") else 403
    assert member.post("/api/devices/fan-livingroom-01/commands", json={"command": "off"}).status_code == expected_for_member
    assert owner.post("/api/devices/fan-livingroom-01/commands", json={"command": "off"}).status_code == 202


def test_a_locked_out_sensor_takes_off_and_nothing_else() -> None:
    owner = fresh_client()
    sensor = "/api/devices/sensor-livingroom-01/commands"
    assert owner.post("/api/telemetry", json=telemetry(1), headers=GW).status_code == 202
    assert owner.post(sensor, json={"command": "off"}).status_code != 202      # healthy: read-only as before

    locked = telemetry(2, level=0, on=False, mode="fault_lockout", fault="boot_loop")
    assert owner.post("/api/telemetry", json=locked, headers=GW).status_code == 202
    assert owner.post(sensor, json={"command": "on"}).status_code != 202
    assert owner.post(sensor, json={"command": "off"}).status_code == 202


def test_second_acknowledgement_loses_the_race() -> None:
    client = fresh_client()
    command = client.post("/api/devices/plug-demo-01/commands", json={"command": "on"}).json()
    body = {"accepted": True, "state": {"on": True, "powerW": 60}}
    assert ack(client, command["id"], body).status_code == 200
    assert ack(client, command["id"], body).status_code == 409


def test_offline_scan_rejects_out_of_range_window() -> None:
    client = fresh_client()
    assert client.post("/api/maintenance/offline-scan?seconds=-9999").status_code == 422


def test_alert_count_survives_a_flood_of_telemetry() -> None:
    client = fresh_client()
    client.post("/api/auth/login", json={"username": "owner", "password": "nope"})  # one warning event
    for sequence in range(1, 121):
        client.post("/api/telemetry", json=telemetry(sequence), headers=GW)
    assert client.get("/api/overview").json()["metrics"]["alerts24h"] == 1


def test_security_headers_and_posture() -> None:
    client = fresh_client()
    response = client.get("/api/security/posture")
    assert "default-src 'self'" in response.headers["content-security-policy"]
    links = {link["id"]: link for link in response.json()["links"]}
    assert links["client-hub"]["status"] == "weak"       # TestClient speaks plain HTTP
    assert links["hub-broker"]["status"] == "unknown"    # never claimed before it is measured


def test_mqtt_drill_without_broker_reports_unreachable_not_safe() -> None:
    client = fresh_client()
    result = client.post("/api/security/drills/mqtt-anonymous").json()
    assert result["outcome"] == "unreachable"
    assert client.get("/api/security/posture").json()["links"][1]["status"] == "unknown"


# ---- v0.4: realtime stream ---------------------------------------------------------------------------------
def test_websocket_requires_a_session() -> None:
    from starlette.websockets import WebSocketDisconnect

    with Hub(fresh_app()) as client:
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("/ws") as stream:   # accepted, so that a browser can read the code below
                stream.receive_json()
        assert closed.value.code == 4401


def test_websocket_rejects_cross_site_origin() -> None:
    from starlette.websockets import WebSocketDisconnect

    with Hub(fresh_app()) as client:
        login(client)
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("/ws", headers={"origin": "https://evil.example"}):
                pass
        assert closed.value.code == 4403


def test_websocket_streams_command_lifecycle() -> None:
    with Hub(fresh_app()) as client:
        login(client)
        with client.websocket_connect("/ws") as stream:
            assert stream.receive_json()["type"] == "hello"
            client.post("/api/telemetry", json=telemetry(1, device="plug-demo-01", on=False, level=0), headers=GW)
            command = client.post("/api/devices/plug-demo-01/commands", json={"command": "on"}).json()
            ack(client, command["id"], {"accepted": True, "state": {"on": True, "powerW": 60, "mode": "running"}})
            seen = []
            while "command_status" not in seen:
                seen.append(stream.receive_json()["type"])
            assert "command" in seen and seen.index("command") < seen.index("command_status")
            assert "device_state" in seen or "event" in seen
