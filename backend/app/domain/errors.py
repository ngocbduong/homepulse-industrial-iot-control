"""What can go wrong, in the hub's own vocabulary.

The application layer raises these. Each adapter decides what they mean on its side: the HTTP adapter turns
them into status codes, the MQTT adapter logs and drops the message. Nothing here knows about either.
"""
from __future__ import annotations


class DomainError(Exception):
    """Base class: a request that is understood but cannot be honoured."""


class UnknownDevice(DomainError):
    pass


class UnknownCommand(DomainError):
    pass


class InvalidReading(DomainError):
    """A measurement outside what the device could physically report."""


class InvalidMessage(DomainError):
    """A message whose shape or sender does not match the contract."""


class DuplicateTelemetry(DomainError):
    """Same device, boot and sequence seen before. Normal under QoS 1; safe to ignore."""


class CommandNotPending(DomainError):
    """The command was already answered or has expired."""


class AnswerFromWrongDevice(DomainError):
    """A device answered a command that was sent to a different device."""


class DeviceOffline(DomainError):
    pass


class UnsupportedCommand(DomainError):
    pass


class NotAllowed(DomainError):
    """The caller's role does not permit this."""
