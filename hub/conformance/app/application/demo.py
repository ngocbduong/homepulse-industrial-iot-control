from __future__ import annotations

import json
import threading
import time

from websockets.sync.client import connect

from ..process import hub

SCENARIOS = ("stay", "leave_again", "manual_off", "everyone_leaves")


class DemoRunner:
    """Plays a scenario in the hub and passes on what a browser would see of it."""

    def __init__(self, _store, publish, speed: float) -> None:
        self._publish, self._speed = publish, speed

    def start(self, scenario_id: str, username: str) -> None:
        credentials = json.dumps({"username": "owner", "password": "owner-test-password"}).encode()
        _, headers, _ = hub.request("POST", "/api/auth/login", credentials)
        cookie = next(value.split(";")[0] for name, value in headers if name.lower() == "set-cookie")
        self._stream = connect(f"ws://127.0.0.1:{hub.port}/ws", additional_headers={"cookie": cookie})
        self._stream.recv()   # hello
        self._watcher = threading.Thread(target=self._watch, daemon=True)
        self._watcher.start()
        hub.do("demo", scenario=scenario_id, user=username, speed=self._speed)

    def _watch(self) -> None:
        for text in self._stream:
            message = json.loads(text)
            self._publish(message)
            if message["type"] == "demo" and not message["running"]:
                return

    def join(self, timeout: float) -> None:
        self._watcher.join(timeout)
        deadline = time.monotonic() + 5
        while hub.do("demo_running") and time.monotonic() < deadline:
            time.sleep(0.01)
        self._stream.close()
