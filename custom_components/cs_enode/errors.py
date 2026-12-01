"""Exceptions for the E-Node integration."""

from __future__ import annotations


class EnodeError(Exception):
    """Base exception for E-Node errors."""


class CannotConnect(EnodeError):
    """Failed to connect to the gateway (Telnet or HTTP)."""


class InvalidAuth(EnodeError):
    """Telnet authentication failed."""


class CannotFetchDevices(EnodeError):
    """Could not fetch the device list from the gateway."""
