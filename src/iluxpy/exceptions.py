"""Exceptions raised by iluxpy."""

from __future__ import annotations


class IluxError(Exception):
    """Base class for all iluxpy errors."""


class InvalidCredentialsError(IluxError, ValueError):
    """A mesh name or password cannot be used (empty or too long)."""


class AuthenticationError(IluxError):
    """The lamp rejected the login: the mesh name or password is wrong."""


class ProtocolError(IluxError):
    """A lamp sent something we could not make sense of."""


class NotConnectedError(IluxError):
    """An operation needed a logged-in connection but there is none."""


class ResponseTimeoutError(IluxError, TimeoutError):
    """A lamp did not answer a request in time."""


class DeviceNotFoundError(IluxError):
    """No lamp advertising the requested mesh was found."""
