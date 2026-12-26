from __future__ import annotations

from types import SimpleNamespace

from ..process import hub


def read_room(_store, _now) -> SimpleNamespace:
    temperature, present, source = hub.do("read_room")
    return SimpleNamespace(temperature_c=temperature, present=present, source=source)


def __getattr__(name: str):
    if name == "HOLD_EPOCH":
        return hub.do("live")["holdEpoch"]
    if name == "SIMULATED_SENSOR":
        return None if hub.do("live")["sensorReleased"] else "sensor-livingroom-01"
    raise AttributeError(name)
