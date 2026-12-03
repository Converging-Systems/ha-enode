"""Support for E-Node gateway fans."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.fan import (
    DIRECTION_FORWARD,
    DIRECTION_REVERSE,
    FanEntity,
    FanEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import EnodeGatewayClient
from .const import (
    CATEGORY_FAN,
    DOMAIN,
    FAN_DIRECTION_DOWN,
    FAN_DIRECTION_UP,
    FAN_SPEED_MAX,
)
from .coordinator import EnodeDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

# Ceiling fans: blowing down (summer) is "forward", up (winter) is "reverse".
_GATEWAY_TO_HA_DIRECTION = {
    FAN_DIRECTION_DOWN: DIRECTION_FORWARD,
    FAN_DIRECTION_UP: DIRECTION_REVERSE,
}
_HA_TO_GATEWAY_DIRECTION = {v: k for k, v in _GATEWAY_TO_HA_DIRECTION.items()}


def _speed_gateway_to_percentage(value: Any) -> int | None:
    """Convert gateway speed 0-240 to a 0-100 percentage."""
    try:
        speed = int(value)
    except (TypeError, ValueError):
        return None
    speed = max(0, min(FAN_SPEED_MAX, speed))
    return round(speed * 100 / FAN_SPEED_MAX)


def _percentage_to_speed_gateway(percentage: int) -> int:
    """Convert a 0-100 percentage to gateway speed 0-240."""
    percentage = max(0, min(100, percentage))
    return round(percentage * FAN_SPEED_MAX / 100)


def _as_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip().lower() in ("true", "on", "1")
    return bool(value)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up E-Node fans from a config entry."""
    coordinator: EnodeDataUpdateCoordinator = entry.runtime_data

    async_add_entities(
        EnodeFan(coordinator, coordinator.client, device)
        for device in coordinator.data or []
        if device.get("CATEGORY") == CATEGORY_FAN and device.get("ADDRESS")
    )


class EnodeFan(CoordinatorEntity[EnodeDataUpdateCoordinator], FanEntity):
    """A fan behind an E-Node gateway."""

    _attr_has_entity_name = True
    _attr_supported_features = (
        FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
        | FanEntityFeature.SET_SPEED
        | FanEntityFeature.DIRECTION
    )

    def __init__(
        self,
        coordinator: EnodeDataUpdateCoordinator,
        client: EnodeGatewayClient,
        device: dict[str, Any],
    ) -> None:
        """Initialize the fan."""
        super().__init__(coordinator)
        self._client = client
        self._address = str(device["ADDRESS"])
        self._device_class = str(device.get("CLASS") or "FAN")
        self._attr_name = device.get("LABEL") or self._address
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{self._address}"
        self._attr_device_info = DeviceInfo(
            identifiers={
                (
                    DOMAIN,
                    coordinator.config_entry.unique_id
                    or coordinator.config_entry.entry_id,
                )
            },
            name=coordinator.config_entry.title,
            manufacturer="E-Node",
        )

    def _status(self) -> dict[str, Any]:
        for device in self.coordinator.data or []:
            if device.get("ADDRESS") == self._address:
                return device.get("STATUS") or {}
        return {}

    @property
    def is_on(self) -> bool | None:
        """Return true if the fan is running."""
        return _as_bool(self._status().get("ON"))

    @property
    def percentage(self) -> int | None:
        """Return the current speed as a percentage (0 when off)."""
        if self.is_on is False:
            return 0
        return _speed_gateway_to_percentage(self._status().get("SPEED"))

    @property
    def current_direction(self) -> str | None:
        """Return forward (blowing down) or reverse (blowing up)."""
        direction = str(self._status().get("DIRECTION") or "").upper()
        return _GATEWAY_TO_HA_DIRECTION.get(direction)

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn the fan on, optionally at a given speed."""
        if percentage is not None:
            await self.async_set_percentage(percentage)
            return
        await self._client.async_fan_turn_on(self._address, self._device_class)
        self.coordinator.async_apply_optimistic_status(self._address, {"ON": True})

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the fan off."""
        await self._client.async_fan_turn_off(self._address, self._device_class)
        self.coordinator.async_apply_optimistic_status(self._address, {"ON": False})

    async def async_set_percentage(self, percentage: int) -> None:
        """Set the speed; 0% turns the fan off."""
        if percentage <= 0:
            await self.async_turn_off()
            return
        speed = max(1, _percentage_to_speed_gateway(percentage))
        await self._client.async_fan_set_speed(
            self._address, self._device_class, speed
        )
        self.coordinator.async_apply_optimistic_status(
            self._address, {"ON": True, "SPEED": speed}
        )

    async def async_set_direction(self, direction: str) -> None:
        """Set the airflow direction."""
        gateway_direction = _HA_TO_GATEWAY_DIRECTION.get(direction)
        if gateway_direction is None:
            _LOGGER.warning("Unsupported fan direction: %s", direction)
            return
        await self._client.async_fan_set_direction(
            self._address, self._device_class, gateway_direction
        )
        self.coordinator.async_apply_optimistic_status(
            self._address, {"DIRECTION": gateway_direction}
        )
