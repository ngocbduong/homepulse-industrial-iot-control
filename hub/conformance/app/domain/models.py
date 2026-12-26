from __future__ import annotations

COMMAND_TTL_S = 30


class DeviceState:
    pass


class Command:
    def __init__(self, fields: dict) -> None:
        self._fields = fields
        self.id, self.device_id = fields["id"], fields["device_id"]

    def model_dump(self, mode: str) -> dict:
        assert mode == "json"
        return self._fields
