"""Security observations for the 3D view: what the hub can honestly say about each link.

Nothing here is assumed. The broker's status is *measured* by the probes below, which do what an intruder on
the network would do first: connect without an identity and try to use a device's command topic.
The probes never use the hub's own certificate: they must see the broker the way a stranger does.
"""
from __future__ import annotations

import json
import os
import secrets
import ssl
import threading
import time
from collections.abc import Callable
from typing import Any

import paho.mqtt.client as mqtt
from ..domain.models import Event
from .sqlite_store import Store

Finish = Callable[[str, str], None]


def broker_uses_tls() -> bool:
    return bool(os.getenv("HOMEPULSE_MQTT_TLS_DIR"))


def hub_tls_files() -> dict[str, str] | None:
    """The hub's own MQTT identity, for its legitimate messages (never for the probes)."""
    directory = os.getenv("HOMEPULSE_MQTT_TLS_DIR")
    if not directory:
        return None
    return {"ca_certs": f"{directory}/ca.crt", "certfile": f"{directory}/client.crt", "keyfile": f"{directory}/client.key"}


def _run_stranger(host: str, port: int, client_id: str, timeout: float, default_detail: str,
                  wire: Callable[[mqtt.Client, Finish], None]) -> dict[str, Any]:
    """Connects with no credentials and no client certificate, lets `wire` attach the attack, waits for a verdict."""
    done = threading.Event()
    result: dict[str, Any] = {"outcome": "blocked", "detail": default_detail}

    def finish(outcome: str, detail: str) -> None:
        if not done.is_set():
            result.update(outcome=outcome, detail=detail)
            done.set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    if broker_uses_tls():
        # A stranger can still speak TLS: it simply has no certificate to show, and does not care whose
        # certificate the broker shows.
        client.tls_set(cert_reqs=ssl.CERT_NONE)
        client.tls_insecure_set(True)
    wire(client, finish)
    client.on_disconnect = lambda *_args: finish(
        "blocked", "the broker closed the connection: no client certificate was presented")
    try:
        client.connect(host, port, keepalive=10)
    except ssl.SSLError as error:
        return {"outcome": "blocked", "detail": f"the broker refused the TLS handshake without a client certificate ({error.reason})"}
    except OSError as error:
        return {"outcome": "unreachable", "detail": f"no MQTT listener at {host}:{port} ({error})"}
    client.loop_start()
    try:
        done.wait(timeout)
    finally:
        client.on_disconnect = None
        client.loop_stop()
        client.disconnect()
    return dict(result)


def probe_anonymous_mqtt(host: str, port: int, timeout: float = 3.0) -> dict[str, Any]:
    """Try to connect without an identity, subscribe to a command topic and publish to it.

    The topic belongs to a device id that does not exist, so no real device can react.
    Outcomes: "open" (message went through), "blocked" (broker refused), "unreachable" (nothing listening).
    """
    probe_id = secrets.token_hex(4)
    topic = f"homepulse/devices/drill-{probe_id}/commands"

    def wire(client: mqtt.Client, finish: Finish) -> None:
        def on_connect(c: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _props: Any = None) -> None:
            if reason_code.is_failure:
                finish("blocked", f"broker refused the anonymous connection ({reason_code})")
            else:
                c.subscribe(topic, qos=1)

        def on_subscribe(c: mqtt.Client, _userdata: Any, _mid: int, reason_codes: Any, _props: Any = None) -> None:
            if any(code.is_failure for code in reason_codes):
                finish("blocked", "connected anonymously, but the ACL refused the command topic")
            else:
                c.publish(topic, '{"id":"drill","command":"on"}', qos=1)

        client.on_connect, client.on_subscribe = on_connect, on_subscribe
        client.on_message = lambda *_args: finish(
            "open", "no credentials needed: connected, subscribed and injected a command message")

    return _run_stranger(host, port, f"drill-{probe_id}", timeout, "no answer from broker within the time limit", wire)


def probe_setpoint_tamper(host: str, port: int, device_id: str, timeout: float = 4.0) -> dict[str, Any]:
    """Send an out-of-range setting straight to a real device, bypassing the hub, and report what happened.

    This is the supermarket-freezer attack in miniature: someone who reaches the control channel asks the
    device for a value no operator would choose. `setLevel 9` is outside the fan's 0..3 range, so a correct
    device must answer NACK and keep its state.
    Outcomes: "blocked" (never reached the device), "refused_by_device" (reached it, device said no),
    "accepted" (device obeyed), "unreachable".
    """
    command_id = f"drill-{secrets.token_hex(6)}"
    base = f"homepulse/devices/{device_id}"

    def wire(client: mqtt.Client, finish: Finish) -> None:
        def on_connect(c: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _props: Any = None) -> None:
            if reason_code.is_failure:
                finish("blocked", f"broker refused the anonymous connection ({reason_code})")
            else:
                c.subscribe(f"{base}/ack", qos=1)

        def on_subscribe(c: mqtt.Client, _userdata: Any, _mid: int, reason_codes: Any, _props: Any = None) -> None:
            if any(code.is_failure for code in reason_codes):
                finish("blocked", "the ACL refused access to the device's topics")
            else:
                c.publish(f"{base}/commands", json.dumps({"id": command_id, "command": "setLevel", "level": 9}), qos=1)

        def on_message(_c: mqtt.Client, _userdata: Any, message: mqtt.MQTTMessage) -> None:
            try:
                answer = json.loads(message.payload)
            except ValueError:
                return
            if not isinstance(answer, dict) or answer.get("commandId") != command_id:
                return
            if answer.get("accepted"):
                finish("accepted", "the device OBEYED an out-of-range setting sent without credentials")
            else:
                finish("refused_by_device", f"the command reached the device, which refused it: {answer.get('reason')}")

        client.on_connect, client.on_subscribe, client.on_message = on_connect, on_subscribe, on_message

    return _run_stranger(host, port, command_id, timeout, "the command never produced an answer from the device", wire)


class SecurityMonitor:
    def __init__(self, store: Store) -> None:
        self._store = store
        self.last_mqtt_probe: dict[str, Any] | None = None

    def login_failed(self, username: str, address: str) -> None:
        self._store.add_event(Event(type="security_login_failed", severity="warning",
                                    message="Failed login attempt",
                                    details={"username": username[:64], "address": address}))

    @staticmethod
    def _broker() -> tuple[str, int] | None:
        host = os.getenv("HOMEPULSE_MQTT_HOST")
        return (host, int(os.getenv("HOMEPULSE_MQTT_PORT", "1883"))) if host else None

    def run_mqtt_probe(self, requested_by: str) -> dict[str, Any]:
        broker = self._broker()
        if broker is None:
            probe = {"outcome": "unreachable", "detail": "HOMEPULSE_MQTT_HOST is not set, so the hub cannot reach a broker"}
        else:
            probe = probe_anonymous_mqtt(*broker)
        probe["checkedAt"] = int(time.time() * 1000)
        self.last_mqtt_probe = probe
        self._store.add_event(Event(
            type="security_drill", severity="critical" if probe["outcome"] == "open" else "info",
            message=f"Attack drill: anonymous MQTT command injection is {probe['outcome'].upper()}",
            details={"drill": "mqtt-anonymous", "requestedBy": requested_by, **probe}))
        return probe

    def run_setpoint_probe(self, requested_by: str, device_id: str) -> dict[str, Any]:
        broker = self._broker()
        if broker is None:
            probe = {"outcome": "unreachable", "detail": "HOMEPULSE_MQTT_HOST is not set, so the hub cannot reach a broker"}
        else:
            probe = probe_setpoint_tamper(*broker, device_id)
        probe["deviceId"] = device_id
        severity = {"accepted": "critical", "refused_by_device": "warning"}.get(probe["outcome"], "info")
        self._store.add_event(Event(
            type="security_drill", severity=severity, device_id=device_id,
            message=f"Attack drill: out-of-range setting sent past the hub was {probe['outcome'].replace('_', ' ').upper()}",
            details={"drill": "setpoint-tamper", "requestedBy": requested_by, **probe}))
        return probe

    def posture(self, client_encrypted: bool) -> dict[str, Any]:
        probe = self.last_mqtt_probe
        tls = broker_uses_tls()
        broker_status = {"open": "open", "blocked": "protected"}.get(probe["outcome"], "unknown") if probe else "unknown"
        broker_note = probe["detail"] if probe else "Not measured yet. Run the attack drill."
        return {
            "links": [
                {"id": "client-hub", "from": "client", "to": "hub", "zone": "user",
                 "protocol": "HTTPS + WSS" if client_encrypted else "HTTP + WS",
                 "identity": "login session (HttpOnly cookie), role-based permissions",
                 "encrypted": client_encrypted, "status": "protected" if client_encrypted else "weak",
                 "note": "Encrypted." if client_encrypted else
                         "Login is enforced, but traffic is not encrypted. Put a TLS reverse proxy in front before "
                         "using this outside a trusted network."},
                {"id": "hub-broker", "from": "hub", "to": "broker", "zone": "hub",
                 "protocol": "MQTT over TLS" if tls else "MQTT",
                 "identity": "certificate CN=hub; ACL: reads device reports, writes commands" if tls
                             else "none towards the broker",
                 "encrypted": tls, "status": broker_status, "note": broker_note},
                {"id": "broker-devices", "from": "broker", "to": "devices", "zone": "device",
                 "protocol": "MQTT over TLS, QoS 1" if tls else "MQTT QoS 1",
                 "identity": "one certificate per device; ACL: each device only its own topics" if tls
                             else "none: devices are not authenticated",
                 "encrypted": tls, "status": broker_status, "note": broker_note},
            ],
            "mqttProbe": probe,
        }
