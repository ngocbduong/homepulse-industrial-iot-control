from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from . import clock


COMMAND_TTL_S = 30
CLOCK_NOT_SET_BEFORE_MS = 1_577_836_800_000   # 2020-01-01: no device of this system has really lived earlier


class DeviceKind(str, Enum):
    fan = "fan"
    light = "light"
    sensor = "sensor"
    smart_plug = "smart_plug"


class DeviceState(BaseModel):
    on: bool = False
    level: int = Field(default=0, ge=0, le=3)
    temperature_c: float | None = Field(default=None, alias="temperatureC")
    humidity_pct: float | None = Field(default=None, alias="humidityPct")
    power_w: float = Field(default=0.0, ge=0, alias="powerW")
    # Reported by the C++ runtime. Without these two fields a FaultLockout is invisible to every client.
    mode: Literal["off", "starting", "running", "fault_lockout"] | None = None
    fault: Literal["none", "over_temperature", "over_current", "sensor_timeout", "boot_loop"] | None = None

    model_config = {"populate_by_name": True}


class Device(BaseModel):
    id: str
    name: str
    kind: DeviceKind
    room: str
    online: bool = False
    boot_id: int = 0
    last_seen: datetime | None = None
    state: DeviceState = Field(default_factory=DeviceState)


class TelemetryIn(BaseModel):
    device_id: str = Field(alias="deviceId", min_length=3, max_length=80)
    # Counts the device's boots. A restart begins a new sequence, so (device, boot, sequence) stays unique.
    boot_id: int = Field(default=0, alias="bootId", ge=0)
    sequence: int = Field(ge=1)
    timestamp_ms: int = Field(alias="timestampMs", ge=0)
    capability: Literal["deviceState"]
    state: DeviceState

    model_config = {"populate_by_name": True}

    @field_validator("timestamp_ms")
    @classmethod
    def timestamp_must_not_be_unreasonably_old(cls, value: int) -> int:
        now_ms = int(datetime.now(tz=timezone.utc).timestamp() * 1000)
        if value < CLOCK_NOT_SET_BEFORE_MS:
            return now_ms   # a microcontroller before its first NTP answer counts from 1970: use the time of arrival
        if value < now_ms - 86_400_000:
            raise ValueError("timestamp is older than 24 hours")
        return value


class CommandIn(BaseModel):
    command: Literal["on", "off", "setLevel"]
    level: int | None = Field(default=None, ge=0, le=3)
    # No `actor` here on purpose: who issued a command comes from the login session, never from the request body.


class CommandRecord(BaseModel):
    id: str = Field(default_factory=lambda: f"cmd-{uuid4().hex[:12]}")
    device_id: str
    command: str
    level: int | None = None
    actor: str
    requested_by: str | None = None
    reason: str | None = None
    status: Literal["pending", "acknowledged", "rejected", "timed_out"] = "pending"
    created_at: datetime = Field(default_factory=clock.now)
    # A command is a wish for now. Past this moment the hub cancels it and the device refuses it.
    expires_at_ms: int = Field(default_factory=lambda: int(clock.now().timestamp() * 1000) + COMMAND_TTL_S * 1000)


class StatusIn(BaseModel):
    online: bool
    boot_id: int | None = Field(default=None, alias="bootId")


class CommandAcknowledgement(BaseModel):
    accepted: bool = True
    state: DeviceState
    reason: str | None = Field(default=None, max_length=160)


class Event(BaseModel):
    id: str = Field(default_factory=lambda: f"evt-{uuid4().hex[:12]}")
    type: str
    severity: Literal["info", "warning", "critical"] = "info"
    device_id: str | None = None
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=clock.now)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=10, max_length=256)
    role: Literal["owner", "member", "guest"]


class User(BaseModel):
    username: str
    role: Literal["owner", "member", "guest"]
