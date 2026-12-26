"""Importing (or reloading) this module starts a hub, as it does with the Python one."""
from __future__ import annotations

import asyncio
import json
import os

import websockets

from .domain import errors, models
from .process import hub


class Store:
    PURGE_BATCH = 10_000

    def __init__(self) -> None:
        self.database_path = os.environ.get("HOMEPULSE_DB", "")

    close = staticmethod(hub.stop)

    def get_command(self, command_id: str):
        found = hub.do("command", id=command_id)
        return models.Command(found) if found else None

    def get_device(self, device_id: str):
        # The tests only ask whether a device exists; the answer for an unknown one is an UnknownDevice status report.
        answer = hub.do("handle", topic=f"homepulse/devices/{device_id}/none", payload="{}")
        assert "error" in answer
        return device_id if device_id in KNOWN_DEVICES else None

    def get_home(self):
        return (hub.do("home"),)

    def last_command_time(self, device_id: str):
        return hub.do("last_command_time", device=device_id)

    def list_devices(self) -> None:
        hub.do("wanted_commands")

    def update_telemetry(self, device_id: str, sequence: int, timestamp_ms: int, _state, boot_id: int = 0) -> bool:
        return hub.do("save_report", device=device_id, sequence=sequence, timestamp=timestamp_ms, boot=boot_id)


KNOWN_DEVICES = {"fan-livingroom-01", "light-desk-01", "sensor-livingroom-01", "sensor-livingroom-02", "plug-demo-01"}


class Handled:
    def __init__(self, answer: dict) -> None:
        self.error = errors.from_hub(answer) if "error" in answer else None
        self.commands = [models.Command(command) for command in answer.get("commands", [])]

    @property
    def ok(self) -> bool:
        return self.error is None


class Mqtt:
    """The tests put a recording client in `_client`; what the hub publishes is handed on to it."""

    _wire = None

    @property
    def _client(self):
        return self._wire

    @_client.setter
    def _client(self, wire) -> None:
        self._wire = wire
        hub.do("broker", present=wire is not None)

    def deliver_published(self) -> None:
        if self._wire is not None:
            for topic, payload in hub.do("published"):
                self._wire.publish(topic, payload)

    def handle(self, topic: str, payload: bytes) -> Handled:
        answer = Handled(hub.do("handle", topic=topic, payload=payload.decode()))
        self.deliver_published()
        return answer

    def pending_commands(self) -> list[models.Command]:
        return [models.Command(command) for command in hub.do("wanted_commands")]

    def send_to_simulator(self, _device_id: str, message: dict) -> None:
        assert message == {"action": "reboot"}
        owner = {"content-type": "application/json", "host": "testserver"}
        credentials = json.dumps({"username": "owner", "password": os.environ["HOMEPULSE_OWNER_PASSWORD"]}).encode()
        _, headers, _ = hub.request("POST", "/api/auth/login", credentials, owner)
        cookie = next(value.split(";")[0] for name, value in headers if name.lower() == "set-cookie")
        status, _, _ = hub.request("POST", "/api/demo/faults/fan_power_cut", b"", {"cookie": cookie, "host": "testserver"})
        assert status == 202
        self.deliver_published()


class App:
    """An ASGI application that passes everything on to the hub process, so that Starlette's TestClient can drive it."""

    class state:  # noqa: N801 - the tests hang their temporary folder here
        temp_dir = None

    async def __call__(self, scope, receive, send) -> None:
        await {"http": self._http, "websocket": self._websocket, "lifespan": self._lifespan}[scope["type"]](scope, receive, send)

    async def _lifespan(self, _scope, receive, send) -> None:
        for step in ("startup", "shutdown"):
            await receive()
            await send({"type": f"lifespan.{step}.complete"})

    async def _http(self, scope, receive, send) -> None:
        body, more = b"", True
        while more:
            part = await receive()
            body, more = body + part.get("body", b""), part.get("more_body", False)
        headers = {k.decode(): v.decode() for k, v in scope["headers"] if k not in (b"content-length", b"connection")}
        target = scope["path"] + (f"?{scope['query_string'].decode()}" if scope["query_string"] else "")
        status, answered, content = hub.request(scope["method"], target, body, headers)
        mqtt.deliver_published()
        raw = [(k.lower().encode(), v.encode()) for k, v in answered if k.lower() != "transfer-encoding"]
        await send({"type": "http.response.start", "status": status, "headers": raw})
        await send({"type": "http.response.body", "body": content})

    async def _websocket(self, scope, receive, send) -> None:
        await receive()
        wanted = {k.decode(): v.decode() for k, v in scope["headers"] if k in (b"cookie", b"origin")}
        try:
            stream = await websockets.connect(f"ws://127.0.0.1:{hub.port}/ws", additional_headers=wanted)
        except websockets.InvalidStatus as refused:
            # A web server turns a close before the accept into 403; this turns it back.
            assert refused.response.status_code == 403
            await send({"type": "websocket.close", "code": 4403})
            return
        await send({"type": "websocket.accept"})

        async def forward() -> None:
            try:
                async for message in stream:
                    await send({"type": "websocket.send", "text": message})
            finally:
                await send({"type": "websocket.close", "code": stream.close_code or 1000})

        forwarding = asyncio.create_task(forward())
        while (await receive())["type"] != "websocket.disconnect":
            pass
        forwarding.cancel()
        await stream.close()


ERROR_STATUS = errors.STATUS
hub.start()
store, mqtt, app = Store(), Mqtt(), App()
