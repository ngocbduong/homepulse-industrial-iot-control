from __future__ import annotations


class DomainError(Exception):
    pass


STATUS: dict[type[DomainError], int] = {}


def _kind(name: str, status: int) -> type[DomainError]:
    kind = type(name, (DomainError,), {})
    STATUS[kind] = status
    return kind


UnknownDevice, UnknownCommand = _kind("UnknownDevice", 404), _kind("UnknownCommand", 404)
InvalidReading, InvalidMessage = _kind("InvalidReading", 422), _kind("InvalidMessage", 422)
UnsupportedCommand = _kind("Unsupported", 422)
DuplicateTelemetry, CommandNotPending = _kind("DuplicateTelemetry", 409), _kind("CommandNotPending", 409)
DeviceOffline = _kind("DeviceOffline", 409)
AnswerFromWrongDevice, NotAllowed = _kind("AnswerFromWrongDevice", 403), _kind("NotAllowed", 403)


def from_hub(answer: dict) -> DomainError:
    name = answer["error"].split("(")[0]
    kind = next(kind for kind in STATUS if kind.__name__ == name)   # an internal error has no kind and fails the test
    assert STATUS[kind] == answer["status"], answer
    return kind(answer["detail"])
