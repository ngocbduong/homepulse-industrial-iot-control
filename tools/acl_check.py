"""Negative tests for the broker: prove what a stranger and a compromised device can NOT do.

Run against the live stack:   docker compose run --rm acl-check

It plays three roles with real certificates from the 'certs' volume:
  stranger  no certificate at all
  light     the desk light's own certificate, as if that device had been taken over
  hub       the hub's certificate, used only as the positive control ("the path works for the rightful owner")
Every "blocked" claim is paired with a control, because "nothing arrived" proves nothing if nothing could arrive.
"""
from __future__ import annotations

import json
import ssl
import sys
import threading
import time

import paho.mqtt.client as mqtt

HOST, PORT, CERTS = "mqtt", 8883, "/allcerts"
FAN, LIGHT = "fan-livingroom-01", "light-desk-01"
WAIT_S = 5.0   # the fan reports every 2 s, so 5 s of silence is silence
results: list[tuple[str, bool]] = []


def check(label: str, ok: bool) -> None:
    results.append((label, ok))
    print(f"{'ok  ' if ok else 'FAIL'}  {label}", flush=True)


def client_as(identity: str, name: str) -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"acl-check-{name}")
    client.tls_set(ca_certs=f"{CERTS}/{identity}/ca.crt", certfile=f"{CERTS}/{identity}/client.crt",
                   keyfile=f"{CERTS}/{identity}/client.key")
    return client


def listen(identity: str, name: str, topic: str) -> tuple[mqtt.Client, list[dict]]:
    """Subscribes as `identity` and collects whatever arrives."""
    received: list[dict] = []
    ready = threading.Event()
    client = client_as(identity, name)
    client.on_connect = lambda c, *_: c.subscribe(topic, qos=1)
    client.on_subscribe = lambda *_: ready.set()

    def on_message(_c, _u, message) -> None:
        try:
            received.append(json.loads(message.payload))
        except ValueError:
            received.append({})

    client.on_message = on_message
    client.connect(HOST, PORT, keepalive=20)
    client.loop_start()
    ready.wait(5)
    return client, received


def publish_as(identity: str, name: str, topic: str, payload: dict) -> None:
    client = client_as(identity, name)
    client.connect(HOST, PORT, keepalive=20)
    client.loop_start()
    time.sleep(0.5)
    client.publish(topic, json.dumps(payload), qos=1).wait_for_publish(3)
    time.sleep(0.3)
    client.loop_stop()
    client.disconnect()


def stop(client: mqtt.Client) -> None:
    client.loop_stop()
    client.disconnect()


# 1. A stranger: TLS, but no certificate to show.
stranger = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="acl-check-stranger")
stranger.tls_set(cert_reqs=ssl.CERT_NONE)
stranger.tls_insecure_set(True)
connected = threading.Event()
stranger.on_connect = lambda _c, _u, _f, reason_code, _p=None: None if reason_code.is_failure else connected.set()
try:
    stranger.connect(HOST, PORT, keepalive=10)
    stranger.loop_start()
    connected.wait(3)
    stranger.loop_stop()
except OSError:
    pass
check("a client without a certificate cannot connect", not connected.is_set())

# 2. The compromised light tries to command the fan. The fan's own subscription is the witness.
witness, commands = listen(FAN, "fan-witness", f"homepulse/devices/{FAN}/commands")
publish_as(LIGHT, "light-attacker", f"homepulse/devices/{FAN}/commands", {"id": "acl-attack", "command": "setLevel", "level": 3})
time.sleep(2)
check("the light's certificate cannot publish a command to the fan", not any(m.get("id") == "acl-attack" for m in commands))
# Control: the hub can. (Level 9 is out of range, so the real fan refuses it and nothing changes.)
publish_as("hub", "hub-control", f"homepulse/devices/{FAN}/commands", {"id": "acl-control", "command": "setLevel", "level": 9})
time.sleep(2)
check("control: the hub's certificate can publish to that same topic", any(m.get("id") == "acl-control" for m in commands))
stop(witness)

# 3. The compromised light tries to read what the other devices report.
spy, overheard = listen(LIGHT, "light-spy", "homepulse/devices/+/telemetry")
hub_ears, heard = listen("hub", "hub-ears", "homepulse/devices/+/telemetry")
time.sleep(WAIT_S)
check("the light's certificate cannot read other devices' telemetry",
      not any(m.get("deviceId") not in (None, LIGHT) for m in overheard))
check("control: the hub hears telemetry on that same subscription", any(m.get("deviceId") == FAN for m in heard))

# 4. The compromised light tries to report AS the fan.
before = len(heard)
publish_as(LIGHT, "light-forger", f"homepulse/devices/{FAN}/telemetry", {"deviceId": FAN, "forged": True})
time.sleep(2)
check("the light's certificate cannot publish telemetry under the fan's name", not any(m.get("forged") for m in heard[before:]))
stop(spy)
stop(hub_ears)

failed = [label for label, ok in results if not ok]
print(f"\n{len(results) - len(failed)} of {len(results)} checks passed")
sys.exit(1 if failed else 0)
