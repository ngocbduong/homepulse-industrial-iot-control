"""Starts a hub process and talks to it. Everything else in this package is a thin name for something in here."""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import tempfile
from typing import Any


class Process:
    def __init__(self) -> None:
        self.port, self._running = 0, None

    def start(self) -> None:
        self.stop()
        self._folder = tempfile.TemporaryDirectory()
        environment = {**os.environ, "HOMEPULSE_LISTEN": "127.0.0.1:0"}
        environment.setdefault("HOMEPULSE_DB", f"{self._folder.name}/hub.db")
        environment.setdefault("HOMEPULSE_OWNER_PASSWORD", "owner-test-password")
        self._running = subprocess.Popen([os.environ["HOMEPULSE_HUB"]], env=environment, text=True, stdout=subprocess.PIPE)
        for line in self._running.stdout:
            if "listening on" in line:
                self.port = int(line.rsplit(":", 1)[1])
                return
        raise RuntimeError(f"the hub ended with status {self._running.wait()}")

    def stop(self) -> None:
        if self._running is not None:
            self._running.terminate()
            self._running.wait(10)
            self._running.stdout.close()
            self._running = None

    def request(self, method: str, path: str, body: bytes = b"", headers: dict[str, str] | None = None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            connection.putrequest(method, path, skip_host="host" in (headers or {}), skip_accept_encoding=True)
            for name, value in {**(headers or {}), "content-length": str(len(body))}.items():
                connection.putheader(name, value)
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, response.getheaders(), response.read()
        finally:
            connection.close()

    def do(self, op: str, **arguments: Any) -> Any:
        body = json.dumps({"op": op, **arguments}).encode()
        status, _, answer = self.request("POST", "/testkit", body, {"content-type": "application/json"})
        assert status == 200, (op, status, answer)
        return json.loads(answer)


hub = Process()
