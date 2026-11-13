"""The hub's MQTT side: the only code that knows topics and payloads.

Before step E this was a separate "gateway" process that polled the hub over REST twice a second. Now it is
an adapter inside the hub: a device report becomes a call to a use case, and a new command is published the
moment it is stored.

`handle()` takes a topic and a payload and returns what happened, without touching the network, so the whole
inbound path can be tested without a broker.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from typing import Any

import paho.mqtt.client as mqtt

from ..application import automation, services
from ..application.ports import Storage
from ..domain.errors import DomainError, InvalidMessage
from ..domain.models import CommandAcknowledgement, CommandRecord, TelemetryIn

DEVICE_TOPICS = ("homepulse/devices/+/telemetry", "homepulse/devices/+/ack", "homepulse/devices/+/status")
HEARTBEAT_TOPIC = "homepulse/hub/heartbeat"
RETRY_EVERY_S = 2.0


@dataclass
class Handled:
    error: DomainError | None = None
    commands: list[CommandRecord] = field(default_factory=list)   # what automation queued as a consequence

    @property
    def ok(self) -> bool:
        return self.error is None


class MqttAdapter:
    def __init__(self, store: Storage, host: str | None, port: int = 1883, tls_files: dict[str, str] | None = None) -> None:
        self._store = store
        self._host, self._port, self._tls_files = host, port, tls_files
        self._client: mqtt.Client | None = None
        self._stop = threading.Event()
        self._retry_thread: threading.Thread | None = None

    # ---- inbound: device -> hub ---------------------------------------------------------------------------
    def handle(self, topic: str, payload: bytes) -> Handled:
        """Who sent a message is decided by its TOPIC: the broker's ACL only lets a device publish under its
        own id. What the payload claims about its sender is never trusted on its own."""
        try:
            parts = topic.split("/")
            if len(parts) != 4 or parts[:2] != ["homepulse", "devices"]:
                raise InvalidMessage("unexpected topic")
            device_id, kind = parts[2], parts[3]
            data = json.loads(payload)
            if not isinstance(data, dict):
                raise InvalidMessage("payload is not an object")
            if kind == "telemetry":
                telemetry = TelemetryIn.model_validate(data)
                if telemetry.device_id != device_id:
                    raise InvalidMessage(f"{device_id} reported as {telemetry.device_id}")
                services.ingest_telemetry(self._store, telemetry)
                return Handled(commands=automation.run(self._store))
            if kind == "ack":
                answer = CommandAcknowledgement.model_validate(
                    {"accepted": data["accepted"], "state": data["state"], "reason": data.get("reason")})
                return Handled(commands=services.acknowledge_command(
                    self._store, str(data["commandId"]), answer, from_device=device_id))
            if kind == "status":
                services.device_connection_changed(self._store, device_id, bool(data["online"]))
                return Handled()
            raise InvalidMessage(f"unexpected message kind '{kind}'")
        except DomainError as error:
            return Handled(error=error)
        except (ValueError, KeyError, TypeError) as error:   # bad JSON, missing field, wrong type, failed validation
            return Handled(error=InvalidMessage(str(error).splitlines()[0][:200]))

    # ---- outbound: hub -> device --------------------------------------------------------------------------
    def pending_commands(self) -> list[CommandRecord]:
        """Commands still waiting for an answer. Expired ones are cancelled first and never returned."""
        services.expire_commands(self._store)
        return self._store.list_all_pending_commands()

    def on_store_change(self, message: dict[str, Any]) -> None:
        """A command was just stored: send it now. (The periodic retry below covers a lost first attempt.)"""
        if message.get("type") == "command":
            self._publish_command(message["command"])

    def _publish_command(self, command: dict[str, Any]) -> None:
        if self._client is not None:
            self._client.publish(f"homepulse/devices/{command['device_id']}/commands", json.dumps(command), qos=1)

    def send_to_simulator(self, device_id: str, message: dict[str, Any]) -> None:
        if self._client is None or not self._client.is_connected():
            raise LookupError("the hub is not connected to a broker, so it cannot reach the device simulators")
        self._client.publish(f"homepulse/devices/{device_id}/sim", json.dumps(message), qos=1)

    # ---- connection ---------------------------------------------------------------------------------------
    def start(self) -> None:
        if not self._host:
            return   # no broker configured (unit tests, or the hub run on its own)
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="homepulse-hub")
        if self._tls_files:
            # The hub's identity towards the broker (CN=hub). The broker's certificate is checked against our CA.
            client.tls_set(**self._tls_files)
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.reconnect_delay_set(min_delay=1, max_delay=10)
        client.connect_async(self._host, self._port, keepalive=30)
        client.loop_start()
        self._client = client
        self._retry_thread = threading.Thread(target=self._retry_loop, daemon=True)
        self._retry_thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._client is not None:
            self._client.loop_stop()
            self._client.disconnect()
            self._client = None

    def _on_connect(self, client: mqtt.Client, _userdata: Any, _flags: Any, reason_code: Any, _props: Any = None) -> None:
        if reason_code.is_failure:
            print(f"[mqtt] broker refused the connection: {reason_code}", flush=True)
            return
        for topic in DEVICE_TOPICS:
            client.subscribe(topic, qos=1)
        print("[mqtt] connected; listening to device reports", flush=True)

    def _on_message(self, _client: mqtt.Client, _userdata: Any, message: mqtt.MQTTMessage) -> None:
        # paho runs this on its network thread and would swallow an exception silently, so nothing may escape.
        try:
            result = self.handle(message.topic, message.payload)
            if not result.ok and type(result.error).__name__ not in ("DuplicateTelemetry", "CommandNotPending"):
                print(f"[mqtt] dropped {message.topic}: {type(result.error).__name__}: {result.error}", flush=True)
        except Exception as error:  # noqa: BLE001 - last line of defence on a library thread
            print(f"[mqtt] failed to handle {message.topic}: {error!r}", flush=True)

    def _retry_loop(self) -> None:
        while not self._stop.wait(RETRY_EVERY_S):
            try:
                for command in self.pending_commands():
                    self._publish_command(command.model_dump(mode="json"))
                # Publishing this proves the hub's own loop is alive, which a broker connection alone would not.
                if self._client is not None:
                    self._client.publish(HEARTBEAT_TOPIC, "1", qos=0)
            except Exception as error:  # noqa: BLE001 - the loop must survive a bad pass
                print(f"[mqtt] retry pass failed: {error!r}", flush=True)
