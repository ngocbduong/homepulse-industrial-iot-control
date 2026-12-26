"""Plays the hub for one emulated ESP32-C3 and checks how it answers. Started by run.sh.

The emulator runs the chip's real software: this firmware, FreeRTOS, lwIP, mbedTLS and esp-mqtt. It has no radio and is
not cycle-exact, so this shows that nothing in the software WAITS, not how fast a real board on real Wi-Fi is.

The device's network card is a TAP interface, so that its TCP talks to Linux's TCP directly. The emulator's default
network answers for the other side, confirms every packet at once, and would hide the waits this test looks for.
"""
import json
import os
import queue
import random
import signal
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import paho.mqtt.client as mqtt

WORK = Path(sys.argv[1])
REPOSITORY = Path(__file__).resolve().parents[3]
DEVICE = "light-desk-01"
CARD = "hp-tap"  # this computer's end of the cable, 10.0.2.2; the device gets 10.0.2.15
COMMANDS = 40
# Either known wait would break these: 1000 ms for a message queued behind esp-mqtt's sleep, 40 ms for one held by TCP.
MEDIAN_LIMIT_MS, WORST_LIMIT_MS = 35.0, 250.0


class Test:
    def __init__(self) -> None:
        self.arrived: queue.Queue = queue.Queue()
        self.processes: list[subprocess.Popen] = []
        config = (REPOSITORY / "mosquitto/mosquitto.conf").read_text(encoding="utf-8")
        config = config.replace("/mosquitto/certs", str(WORK / "certs"))
        config = config.replace("/mosquitto/config", str(REPOSITORY / "mosquitto"))
        (WORK / "mosquitto.conf").write_text(config + "\nuser root\n", encoding="utf-8")

    def run(self, name: str, *command: str) -> subprocess.Popen:
        with open(WORK / f"{name}.log", "a", encoding="utf-8") as log:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        self.processes.append(process)
        return process

    def start_broker(self) -> None:
        self.broker = self.run("broker", "mosquitto", "-c", str(WORK / "mosquitto.conf"))

    def start_network(self) -> None:
        subprocess.run(["ip", "link", "delete", CARD], stderr=subprocess.DEVNULL)
        for command in (f"tuntap add dev {CARD} mode tap", f"addr add 10.0.2.2/24 dev {CARD}", f"link set {CARD} up"):
            subprocess.run(["ip", *command.split()], check=True)
        self.run("dhcp", "dnsmasq", "--no-daemon", "--conf-file=/dev/null", "--port=0", f"--interface={CARD}",
                 "--bind-interfaces", "--dhcp-range=10.0.2.15,10.0.2.15,1h", f"--dhcp-leasefile={WORK}/dhcp.leases")

    def connect(self) -> None:
        hub = mqtt.Client(**({"callback_api_version": mqtt.CallbackAPIVersion.VERSION1}
                             if hasattr(mqtt, "CallbackAPIVersion") else {}), client_id="hub")
        certs = WORK / "certs"
        hub.tls_set(str(certs / "ca.crt"), str(certs / "hub.crt"), str(certs / "hub.key"))
        hub.on_connect = lambda client, *_: client.subscribe([(f"homepulse/devices/{DEVICE}/{kind}", 1)
                                                              for kind in ("ack", "status", "telemetry")])
        # Paho hands the TLS socket's file descriptor over; the option belongs to the TCP socket below it.
        hub.on_socket_open = lambda _c, _u, sock: sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        hub.on_message = lambda _c, _u, m: self.arrived.put((time.perf_counter(), m.topic.rsplit("/", 1)[1],
                                                             json.loads(m.payload)))
        for _ in range(50):
            try:
                hub.connect("localhost", 8883)
                break
            except OSError:
                time.sleep(0.1)
        hub.reconnect_delay_set(1, 1)
        hub.loop_start()
        self.hub = hub

    def wait_for(self, kind: str, matches, seconds: float) -> tuple[float, dict]:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                at, arrived_kind, body = self.arrived.get(timeout=left)
            except queue.Empty:
                break
            if arrived_kind == kind and matches(body):
                return at, body
        raise AssertionError(f"no {kind} from the device within {seconds:.0f} s")

    def measure(self, title: str) -> None:
        delays, dice, heartbeat = [], random.Random(1), 0.0
        for number in range(COMMANDS):
            # Uneven pauses, so that commands meet the device at every point of its cycles.
            time.sleep(dice.uniform(0.05, 0.9))
            if time.monotonic() - heartbeat > 2:
                heartbeat = time.monotonic()
                self.hub.publish("homepulse/hub/heartbeat", "1")
            wanted, command_id = number % 2 == 0, f"{title}-{number}"
            sent = time.perf_counter()
            self.hub.publish(f"homepulse/devices/{DEVICE}/commands", json.dumps({
                "id": command_id, "command": "on" if wanted else "off", "level": None,
                "expires_at_ms": int(time.time() * 1000) + 30_000}), qos=1)
            at, answer = self.wait_for("ack", lambda body: True, 5)
            assert answer["commandId"] == command_id, f"expected the answer to {command_id}, got {answer}"
            assert answer["accepted"] and answer["state"]["on"] == wanted, answer
            delays.append((at - sent) * 1000)
        median, worst = statistics.median(delays), max(delays)
        p95 = statistics.quantiles(delays, n=20)[18]
        print(f"{title}: {COMMANDS} commands, answer after median {median:.1f} ms, p95 {p95:.1f} ms, worst {worst:.1f} ms",
              flush=True)
        self.failed = getattr(self, "failed", False) or median > MEDIAN_LIMIT_MS or worst > WORST_LIMIT_MS

    def go(self) -> None:
        self.start_network()
        self.start_broker()
        self.connect()
        self.run("device", "idf.py", "-B", str(WORK / "firmware"), "qemu", "--qemu-extra-args",
                 f"-nic tap,model=open_eth,ifname={CARD},script=no,downscript=no")
        self.wait_for("status", lambda body: body["online"], 90)
        _, report = self.wait_for("telemetry", lambda body: True, 10)
        print(f"the device is online and reports: {json.dumps(report)}", flush=True)
        self.measure("first connection")
        # A new connection is a new socket: everything set on the old one is gone.
        self.broker.kill()
        self.broker.wait()
        self.start_broker()
        self.wait_for("status", lambda body: body["online"], 60)
        self.measure("after the broker restarted")
        log = (WORK / "device.log").read_text(encoding="utf-8", errors="replace")
        assert "Guru Meditation" not in log and "abort()" not in log, "the firmware crashed"
        assert not self.failed, f"too slow: the limits are {MEDIAN_LIMIT_MS} ms median, {WORST_LIMIT_MS} ms worst"

    def stop(self) -> None:
        for process in self.processes:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


test = Test()
for old_log in WORK.glob("*.log"):
    if old_log.name != "build.log":
        old_log.unlink()
try:
    test.go()
    print("PASSED")
except AssertionError as failure:
    log = WORK / "device.log"
    print("".join(log.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[-40:]) if log.exists() else "")
    print(f"FAILED: {failure}")
    sys.exit(1)
finally:
    test.stop()
