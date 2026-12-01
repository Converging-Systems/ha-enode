"""Support for E-Node gateway lights."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import EnodeGatewayClient
from .const import (
    BRIGHTNESS_MAX,
    CONTROL_HSV,
    CONTROL_HSVT,
    CONTROL_V,
    CONTROL_VT,
    DOMAIN,
    HUE_MAX,
    SATURATION_MAX,
)
from .coordinator import EnodeDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

def _brightness_gateway_to_ha(value: int | str) -> int:
    """Convert gateway brightness 0-240 to HA 0-255."""
    v = int(value) if isinstance(value, str) else value
    return round((v * 255) / BRIGHTNESS_MAX) if BRIGHTNESS_MAX else 0


def _brightness_ha_to_gateway(value: int) -> int:
    """Convert HA brightness 0-255 to gateway 0-240."""
    return round((value * BRIGHTNESS_MAX) / 255)


def _hue_ha_to_gateway(value: float) -> int:
    """Convert HA hue 0-360 to gateway 0-240."""
    return round((value * HUE_MAX) / 360)


def _hue_gateway_to_ha(value: int | str) -> float:
    """Convert gateway hue 0-240 to HA 0-360."""
    v = int(value) if isinstance(value, str) else value
    return (v * 360) / HUE_MAX if HUE_MAX else 0


def _saturation_ha_to_gateway(value: float) -> int:
    """Convert HA saturation 0-100 to gateway 0-240."""
    return round((value * SATURATION_MAX) / 100)


def _saturation_gateway_to_ha(value: int | str) -> float:
    """Convert gateway saturation 0-240 to HA 0-100."""
    v = int(value) if isinstance(value, str) else value
    return (v * 100) / SATURATION_MAX if SATURATION_MAX else 0


def _device_status(coordinator: EnodeDataUpdateCoordinator, address: str) -> dict[str, Any]:
    """Return STATUS dict for a device by address, or empty dict."""
    for dev in coordinator.data or []:
        if dev.get("ADDRESS") == address:
            return dev.get("STATUS") or {}
    return {}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up E-Node lights from a config entry."""
    coordinator: EnodeDataUpdateCoordinator = entry.runtime_data
    client = coordinator.client

    entities: list[EnodeLight] = []
    for device in coordinator.data or []:
        if device.get("CATEGORY") != "light":
            continue
        control = device.get("CONTROL") or ""
        address = device.get("ADDRESS")
        if not address:
            continue
        if control in (CONTROL_V, CONTROL_VT, CONTROL_HSV, CONTROL_HSVT):
            entities.append(
                EnodeLight(coordinator, client, device, control),
            )

    async_add_entities(entities)


class EnodeLight(CoordinatorEntity[EnodeDataUpdateCoordinator], LightEntity):
    """Representation of an E-Node light."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: EnodeDataUpdateCoordinator,
        client: EnodeGatewayClient,
        device: dict[str, Any],
        control: str,
    ) -> None:
        """Initialize the light."""
        super().__init__(coordinator)
        self._client = client
        self._device = device
        self._control = control
        self._address = str(device.get("ADDRESS", ""))
        self._device_class = str(device.get("CLASS", "LED"))
        self._attr_name = device.get("LABEL") or self._address
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{self._address}"
        self._warm_kelvin = self._parse_int(device.get("WARM"), 2700)
        self._cool_kelvin = self._parse_int(device.get("COOL"), 6500)

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.config_entry.unique_id or coordinator.config_entry.entry_id)},
            name=coordinator.config_entry.title,
            manufacturer="E-Node",
        )

        if control == CONTROL_V:
            self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
        elif control == CONTROL_VT:
            self._attr_supported_color_modes = {ColorMode.COLOR_TEMP}
            self._attr_min_color_temp_kelvin = self._warm_kelvin
            self._attr_max_color_temp_kelvin = self._cool_kelvin
        elif control == CONTROL_HSV:
            self._attr_supported_color_modes = {ColorMode.HS}
        else:
            self._attr_supported_color_modes = {ColorMode.HS, ColorMode.COLOR_TEMP}
            self._attr_min_color_temp_kelvin = self._warm_kelvin
            self._attr_max_color_temp_kelvin = self._cool_kelvin

    @staticmethod
    def _parse_int(value: Any, default: int) -> int:
        """Parse int from string or int."""
        if value is None:
            return default
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def _status(self) -> dict[str, Any]:
        """Current device status from coordinator data."""
        return _device_status(self.coordinator, self._address)

    @property
    def is_on(self) -> bool | None:
        """Return true if light is on."""
        status = self._status()
        on_val = status.get("ON")
        if on_val is None:
            return None
        # Handle both boolean and string "true"/"false" from gateway
        if isinstance(on_val, str):
            return on_val.lower() == "true"
        return bool(on_val)

    @property
    def brightness(self) -> int | None:
        """Return brightness 0-255."""
        status = self._status()
        b = status.get("BRIGHTNESS")
        if b is None:
            return None
        return _brightness_gateway_to_ha(b)

    @property
    def hs_color(self) -> tuple[float, float] | None:
        """Return hue and saturation (0-360, 0-100)."""
        if self._control not in (CONTROL_HSV, CONTROL_HSVT):
            return None
        status = self._status()
        hue = status.get("HUE")
        sat = status.get("SATURATION")
        if hue is None and sat is None:
            return None
        h = _hue_gateway_to_ha(hue if hue is not None else 0)
        s = _saturation_gateway_to_ha(sat if sat is not None else 0)
        return (h, s)

    @property
    def color_temp_kelvin(self) -> int | None:
        """Return color temperature in Kelvin."""
        if self._control not in (CONTROL_VT, CONTROL_HSVT):
            return None
        status = self._status()
        temp = status.get("TEMPERATURE")
        if temp is None:
            return None
        return self._parse_int(temp, self._warm_kelvin)

    @property
    def color_mode(self) -> ColorMode:
        """Return current color mode."""
        if self._control == CONTROL_V:
            return ColorMode.BRIGHTNESS
        if self._control == CONTROL_VT:
            return ColorMode.COLOR_TEMP
        if self._control == CONTROL_HSV:
            return ColorMode.HS
        
        # HSVT: Determine mode based on current state
        # If saturation is low (< 10%), we're in color temperature mode
        # Otherwise, we're in HSV mode
        status = self._status()
        sat = self._parse_int(status.get("SATURATION", 0), 0)
        if sat < 10:
            return ColorMode.COLOR_TEMP
        return ColorMode.HS

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on."""
        # Get current status BEFORE optimistic update
        current_status = self._status()
        
        # Optimistically update cache
        status_update = {"ON": True}
        
        if self._control == CONTROL_V:
            if ATTR_BRIGHTNESS in kwargs:
                b = _brightness_ha_to_gateway(kwargs[ATTR_BRIGHTNESS])
                status_update["BRIGHTNESS"] = b
                await self._client.async_set_brightness(
                    self._address, self._device_class, b
                )
            else:
                # Simple ON - preserve or use default brightness
                b_val = current_status.get("BRIGHTNESS", BRIGHTNESS_MAX)
                b = self._parse_int(b_val, BRIGHTNESS_MAX)
                if b == 0:
                    b = BRIGHTNESS_MAX
                status_update["BRIGHTNESS"] = b
                await self._client.async_turn_on(self._address, self._device_class)
        elif self._control == CONTROL_VT:
            # Check if user is changing temperature or brightness
            if ATTR_COLOR_TEMP_KELVIN in kwargs or ATTR_BRIGHTNESS in kwargs:
                # User is changing parameters, send CCT command
                temp = kwargs.get(ATTR_COLOR_TEMP_KELVIN, self.color_temp_kelvin or self._warm_kelvin)
                b_val = current_status.get("BRIGHTNESS", BRIGHTNESS_MAX)
                b = self._parse_int(b_val, BRIGHTNESS_MAX)
                if ATTR_BRIGHTNESS in kwargs:
                    b = _brightness_ha_to_gateway(kwargs[ATTR_BRIGHTNESS])
                # If brightness is 0 (light was off), use max brightness
                if b == 0:
                    b = BRIGHTNESS_MAX
                status_update["BRIGHTNESS"] = b
                status_update["TEMPERATURE"] = temp
                await self._client.async_set_cct(
                    self._address, self._device_class, temp, b
                )
            else:
                # Simple ON - no parameters changed
                b_val = current_status.get("BRIGHTNESS", BRIGHTNESS_MAX)
                b = self._parse_int(b_val, BRIGHTNESS_MAX)
                if b == 0:
                    b = BRIGHTNESS_MAX
                status_update["BRIGHTNESS"] = b
                # Preserve current temperature
                temp = self.color_temp_kelvin or self._warm_kelvin
                status_update["TEMPERATURE"] = temp
                await self._client.async_turn_on(self._address, self._device_class)
        elif self._control == CONTROL_HSV:
            # Check if user is changing color or brightness
            if ATTR_HS_COLOR in kwargs or ATTR_BRIGHTNESS in kwargs:
                # User is changing parameters, send HSV command
                # Preserve current color values if not being changed
                hue = self._parse_int(current_status.get("HUE", 0), 0)
                sat = self._parse_int(current_status.get("SATURATION", SATURATION_MAX), SATURATION_MAX)
                b = BRIGHTNESS_MAX
                
                if ATTR_HS_COLOR in kwargs:
                    hue = _hue_ha_to_gateway(kwargs[ATTR_HS_COLOR][0])
                    sat = _saturation_ha_to_gateway(kwargs[ATTR_HS_COLOR][1])
                if ATTR_BRIGHTNESS in kwargs:
                    b = _brightness_ha_to_gateway(kwargs[ATTR_BRIGHTNESS])
                else:
                    b_val = current_status.get("BRIGHTNESS", BRIGHTNESS_MAX)
                    b = self._parse_int(b_val, BRIGHTNESS_MAX)
                    # If brightness is 0 (light was off), use max brightness
                    if b == 0:
                        b = BRIGHTNESS_MAX
                status_update["BRIGHTNESS"] = b
                status_update["HUE"] = hue
                status_update["SATURATION"] = sat
                await self._client.async_set_hsv(
                    self._address, self._device_class, hue, sat, b
                )
            else:
                # Simple ON - no parameters changed
                b_val = current_status.get("BRIGHTNESS", BRIGHTNESS_MAX)
                b = self._parse_int(b_val, BRIGHTNESS_MAX)
                if b == 0:
                    b = BRIGHTNESS_MAX
                status_update["BRIGHTNESS"] = b
                # Preserve current color
                hue = self._parse_int(current_status.get("HUE", 0), 0)
                sat = self._parse_int(current_status.get("SATURATION", SATURATION_MAX), SATURATION_MAX)
                status_update["HUE"] = hue
                status_update["SATURATION"] = sat
                await self._client.async_turn_on(self._address, self._device_class)
        else:
            # HSVT - can use both color temperature and HSV
            b = BRIGHTNESS_MAX
            
            # Determine which mode the user wants based on what they're changing
            if ATTR_HS_COLOR in kwargs:
                # User is setting HSV color
                hue = _hue_ha_to_gateway(kwargs[ATTR_HS_COLOR][0])
                sat = _saturation_ha_to_gateway(kwargs[ATTR_HS_COLOR][1])
                temp = self.color_temp_kelvin or self._warm_kelvin
                
                if ATTR_BRIGHTNESS in kwargs:
                    b = _brightness_ha_to_gateway(kwargs[ATTR_BRIGHTNESS])
                else:
                    b_val = current_status.get("BRIGHTNESS", BRIGHTNESS_MAX)
                    b = self._parse_int(b_val, BRIGHTNESS_MAX)
                    if b == 0:
                        b = BRIGHTNESS_MAX
                
                status_update["BRIGHTNESS"] = b
                status_update["HUE"] = hue
                status_update["SATURATION"] = sat
                status_update["TEMPERATURE"] = temp
                
                # Send HSV command for color
                await self._client.async_set_hsv(
                    self._address, self._device_class, hue, sat, b
                )
                
            elif ATTR_COLOR_TEMP_KELVIN in kwargs:
                # User is setting color temperature (white)
                temp = kwargs[ATTR_COLOR_TEMP_KELVIN]
                # Set saturation to 0 for pure white
                hue = 0
                sat = 0
                
                if ATTR_BRIGHTNESS in kwargs:
                    b = _brightness_ha_to_gateway(kwargs[ATTR_BRIGHTNESS])
                else:
                    b_val = current_status.get("BRIGHTNESS", BRIGHTNESS_MAX)
                    b = self._parse_int(b_val, BRIGHTNESS_MAX)
                    if b == 0:
                        b = BRIGHTNESS_MAX
                
                status_update["BRIGHTNESS"] = b
                status_update["TEMPERATURE"] = temp
                status_update["HUE"] = hue
                status_update["SATURATION"] = sat
                
                # Send CCT command for white
                await self._client.async_set_cct(
                    self._address, self._device_class, temp, b
                )
                
            else:
                # No color/temperature/brightness change - simple ON
                if ATTR_BRIGHTNESS in kwargs:
                    # Only brightness is being changed
                    b = _brightness_ha_to_gateway(kwargs[ATTR_BRIGHTNESS])
                    
                    # Preserve current color/temperature
                    hue = self._parse_int(current_status.get("HUE", 0), 0)
                    sat = self._parse_int(current_status.get("SATURATION", 0), 0)
                    temp = self.color_temp_kelvin or self._warm_kelvin
                    
                    status_update["BRIGHTNESS"] = b
                    status_update["HUE"] = hue
                    status_update["SATURATION"] = sat
                    status_update["TEMPERATURE"] = temp
                    
                    # Send appropriate command based on current mode
                    if sat < 10:
                        # Currently in color temperature mode
                        await self._client.async_set_cct(
                            self._address, self._device_class, temp, b
                        )
                    else:
                        # Currently in HSV mode
                        await self._client.async_set_hsv(
                            self._address, self._device_class, hue, sat, b
                        )
                else:
                    # Simple ON - no parameters changed
                    b_val = current_status.get("BRIGHTNESS", BRIGHTNESS_MAX)
                    b = self._parse_int(b_val, BRIGHTNESS_MAX)
                    if b == 0:
                        b = BRIGHTNESS_MAX
                    
                    # Preserve current color/temperature
                    hue = self._parse_int(current_status.get("HUE", 0), 0)
                    sat = self._parse_int(current_status.get("SATURATION", 0), 0)
                    temp = self.color_temp_kelvin or self._warm_kelvin
                    
                    status_update["BRIGHTNESS"] = b
                    status_update["HUE"] = hue
                    status_update["SATURATION"] = sat
                    status_update["TEMPERATURE"] = temp
                    
                    await self._client.async_turn_on(self._address, self._device_class)
        
        # Update coordinator cache with optimistic state AFTER sending command
        current_device_status = current_status.copy()
        current_device_status.update(status_update)
        self.coordinator._device_status_cache[self._address] = current_device_status
        
        # Record that we sent a command (to ignore feedback temporarily)
        self.coordinator.record_command_sent(self._address)
        
        _LOGGER.debug(
            "Optimistic update for %s: %s", 
            self._address, 
            current_device_status
        )
        
        # Update the device in coordinator.data directly
        if self.coordinator.data:
            for device in self.coordinator.data:
                if device.get("ADDRESS") == self._address:
                    device["STATUS"] = current_device_status
                    _LOGGER.debug("Updated device %s in coordinator.data", self._address)
                    break
        
        # Notify listeners of the update
        self.coordinator.async_set_updated_data(self.coordinator.data)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        await self._client.async_turn_off(self._address, self._device_class)
        
        # Optimistically update cache - preserve other fields
        current_status = self._status().copy()
        current_status["ON"] = False
        self.coordinator._device_status_cache[self._address] = current_status
        
        # Record that we sent a command (to ignore feedback temporarily)
        self.coordinator.record_command_sent(self._address)
        
        # Update the device in coordinator.data directly
        if self.coordinator.data:
            for device in self.coordinator.data:
                if device.get("ADDRESS") == self._address:
                    device["STATUS"] = current_status
                    break
        
        # Notify listeners of the update
        self.coordinator.async_set_updated_data(self.coordinator.data)
