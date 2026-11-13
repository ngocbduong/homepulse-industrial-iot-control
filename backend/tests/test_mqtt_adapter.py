"""The MQTT adapter without a broker: what it accepts, what it drops, and what it sends."""
from __future__ import annotations

import json

from app.domain import clock, errors
from app.domain.models import COMMAND_TTL_S
from test_api import fresh_client, telemetry

FAN, LIGHT, PLUG = "fan-livingroom-01", "light-desk-01", "plug-demo-01"


class FakeClient:
    """Stands in for paho's client and records what the adapter publishes."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict | str]] = []

    def publish(self, topic: str, payload: str, qos: int = 0):
        try:
            self.published.append((topic, json.loads(payload)))
        except ValueError:
            self.published.append((topic, payload))

    def is_connected(self) -> bool:
        return True


def hub():
    client = fresh_client()
    import app.main as main

    main.mqtt._client = FakeClient()
    return client, main.mqtt, main.mqtt._client


def send(adapter, topic: str, body) -> errors.DomainError | None:
    return adapter.handle(topic, body if isinstance(body, bytes) else json.dumps(body).encode()).error


# ---- inbound ---------------------------------------------------------------------------------------------------
def test_a_device_cannot_report_under_another_devices_name() -> None:
    client, adapter, _ = hub()
    forged = telemetry(1, device=FAN, on=True, level=3)                 # payload says "fan"...
    error = send(adapter, f"homepulse/devices/{LIGHT}/telemetry", forged)   # ...but it arrived on the light's topic
    assert isinstance(error, errors.InvalidMessage)
    fan = next(d for d in client.get("/api/devices").json() if d["id"] == FAN)
    assert fan["state"]["on"] is False


def test_an_answer_from_the_wrong_device_is_refused_and_recorded() -> None:
    client, adapter, _ = hub()
    command = client.post(f"/api/devices/{PLUG}/commands", json={"command": "on"}).json()
    answer = {"commandId": command["id"], "accepted": True, "state": {"on": True, "powerW": 60}}
    assert isinstance(send(adapter, f"homepulse/devices/{LIGHT}/ack", answer), errors.AnswerFromWrongDevice)
    assert send(adapter, f"homepulse/devices/{PLUG}/ack", answer) is None       # the rightful device still can


def test_malformed_messages_are_dropped_not_raised() -> None:
    _, adapter, _ = hub()
    for topic, body in [
        (f"homepulse/devices/{FAN}/telemetry", b"not json"),
        (f"homepulse/devices/{FAN}/telemetry", b"[1, 2, 3]"),
        (f"homepulse/devices/{FAN}/telemetry", {"deviceId": FAN}),            # required fields missing
        (f"homepulse/devices/{FAN}/ack", {"accepted": True}),                  # no commandId, no state
        (f"homepulse/devices/{FAN}/status", {}),
        (f"homepulse/devices/{FAN}/firmware", {"x": 1}),                        # a kind the hub does not know
        ("homepulse/somewhere/else", {"x": 1}),
        (f"homepulse/devices/{FAN}/telemetry", telemetry(1, device=FAN, temperature=900)),
    ]:
        assert isinstance(send(adapter, topic, body), errors.DomainError), (topic, body)


def test_duplicate_delivery_is_reported_as_duplicate_and_changes_nothing() -> None:
    _, adapter, _ = hub()
    report = telemetry(5, device=PLUG, on=False, level=0)
    assert send(adapter, f"homepulse/devices/{PLUG}/telemetry", report) is None
    assert isinstance(send(adapter, f"homepulse/devices/{PLUG}/telemetry", report), errors.DuplicateTelemetry)


def test_status_for_an_unknown_device_is_an_error_not_a_crash() -> None:
    _, adapter, _ = hub()
    assert isinstance(send(adapter, "homepulse/devices/ghost-99/status", {"online": True}), errors.UnknownDevice)


# ---- outbound --------------------------------------------------------------------------------------------------
def test_a_new_command_is_published_at_once_to_that_devices_topic() -> None:
    client, _, wire = hub()
    command = client.post(f"/api/devices/{PLUG}/commands", json={"command": "on"}).json()
    topic, payload = wire.published[-1]
    assert topic == f"homepulse/devices/{PLUG}/commands"
    assert (payload["id"], payload["command"], payload["expires_at_ms"]) == (command["id"], "on", command["expires_at_ms"])


def test_automation_commands_are_published_too() -> None:
    from test_automation import Home

    home = Home()
    import app.main as main

    main.mqtt._client = wire = FakeClient()
    queued = home.settle_in(29.5)
    assert [(t, p["id"], p["level"]) for t, p in wire.published] == [(f"homepulse/devices/{FAN}/commands", queued[0]["id"], 2)]


def test_retry_offers_only_commands_that_are_still_wanted() -> None:
    client, adapter, _ = hub()
    answered = client.post(f"/api/devices/{PLUG}/commands", json={"command": "on"}).json()
    waiting = client.post(f"/api/devices/{LIGHT}/commands", json={"command": "on"}).json()
    send(adapter, f"homepulse/devices/{PLUG}/ack", {"commandId": answered["id"], "accepted": True, "state": {"on": True}})
    assert [c.id for c in adapter.pending_commands()] == [waiting["id"]]
    clock.advance(COMMAND_TTL_S + 1)
    assert adapter.pending_commands() == []                                   # expired: never sent again


def test_simulator_messages_need_a_broker_connection() -> None:
    client, adapter, wire = hub()
    adapter.send_to_simulator(FAN, {"action": "reboot"})
    assert wire.published[-1] == (f"homepulse/devices/{FAN}/sim", {"action": "reboot"})
    adapter._client = None
    assert client.post("/api/demo/faults/fan_power_cut").status_code == 503
