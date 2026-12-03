"""Data update coordinator for E-Node gateway."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from typing import Any

from homeassistant.components.ssdp import SsdpChange
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    OFFLINE_SCAN_INTERVAL_SECONDS,
    SCAN_INTERVAL_SECONDS,
    SSDP_RECOVERY_DELAY_SECONDS,
    SSDP_REFRESH_DEBOUNCE_SECONDS,
)
from .ssdp_utils import ssdp_bootid
from .client import EnodeGatewayClient
from .errors import CannotConnect, CannotFetchDevices, InvalidAuth

_LOGGER = logging.getLogger(__name__)

# Ignore feedback for this many seconds after sending a command
# Set to 10 seconds to account for long fade transitions
FEEDBACK_IGNORE_DURATION = 10.0


class EnodeDataUpdateCoordinator(DataUpdateCoordinator[list[dict[str, Any]]]):
    """Coordinator that fetches device list and status from the E-Node gateway."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: EnodeGatewayClient,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
            config_entry=config_entry,
        )
        self.client = client
        self._device_status_cache: dict[str, dict[str, Any]] = {}
        self._last_command_time: dict[str, float] = {}
        self._gateway_offline = False
        self._ssdp_refresh_task: asyncio.Task[None] | None = None
        self._last_ssdp_refresh_attempt = 0.0
        self._last_ssdp_bootid: str | None = None

    def needs_recovery_refresh(self) -> bool:
        """Return True when gateway state should be refreshed from the network."""
        return self._gateway_offline or not self.last_update_successful

    async def async_handle_ssdp_announcement(
        self, service_info: SsdpServiceInfo, change: SsdpChange
    ) -> None:
        """Handle SSDP NOTIFY when the gateway announces itself on the network."""
        if change is SsdpChange.BYEBYE:
            return

        bootid = ssdp_bootid(service_info)
        bootid_changed = False
        if bootid:
            if self._last_ssdp_bootid is None:
                self._last_ssdp_bootid = bootid
            elif bootid != self._last_ssdp_bootid:
                bootid_changed = True
                _LOGGER.info(
                    "SSDP BOOTID changed (%s -> %s), gateway likely rebooted",
                    self._last_ssdp_bootid,
                    bootid,
                )
                self._last_ssdp_bootid = bootid

        feedback_dead = (
            self.client._feedback_task is None or self.client._feedback_task.done()
        )
        should_refresh = (
            self.needs_recovery_refresh()
            or bootid_changed
            or feedback_dead
        )

        if not should_refresh:
            _LOGGER.debug("Ignoring SSDP NOTIFY (gateway already online)")
            return

        _LOGGER.info(
            "SSDP NOTIFY for gateway (recovery=%s, bootid_changed=%s, feedback_dead=%s)",
            self.needs_recovery_refresh(),
            bootid_changed,
            feedback_dead,
        )

        await self.async_request_ssdp_recovery_refresh()

    async def async_request_ssdp_recovery_refresh(self) -> None:
        """Schedule a coordinator refresh after SSDP announces the gateway."""
        now = time.monotonic()
        if now - self._last_ssdp_refresh_attempt < SSDP_REFRESH_DEBOUNCE_SECONDS:
            return

        if self._ssdp_refresh_task is not None and not self._ssdp_refresh_task.done():
            return

        self._last_ssdp_refresh_attempt = now

        async def _delayed_refresh() -> None:
            try:
                await asyncio.sleep(SSDP_RECOVERY_DELAY_SECONDS)
                _LOGGER.info(
                    "SSDP announcement received, refreshing gateway state"
                )
                try:
                    await self.async_request_refresh(force=True)
                except TypeError:
                    await self.async_request_refresh()
            except asyncio.CancelledError:
                pass

        self._ssdp_refresh_task = self.hass.async_create_task(_delayed_refresh())

    async def async_cancel_ssdp_recovery_refresh(self) -> None:
        """Cancel a pending SSDP-triggered refresh."""
        if self._ssdp_refresh_task is not None and not self._ssdp_refresh_task.done():
            self._ssdp_refresh_task.cancel()
            try:
                await self._ssdp_refresh_task
            except asyncio.CancelledError:
                pass
        self._ssdp_refresh_task = None

    async def _async_setup(self) -> None:
        """Set up the coordinator."""
        # Register for async feedback
        self.client.register_feedback_callback(self._handle_feedback)
        # Start feedback listener
        await self.client.async_start_feedback_listener()

    async def _async_mark_gateway_offline(self) -> None:
        """Close Telnet feedback and mark gateway offline."""
        if not self._gateway_offline:
            _LOGGER.info(
                "Gateway appears offline, closing Telnet feedback session and "
                "polling every %s seconds until it recovers",
                OFFLINE_SCAN_INTERVAL_SECONDS,
            )
        self._gateway_offline = True
        # Poll faster while offline so we recover promptly without relying on SSDP.
        self.update_interval = timedelta(seconds=OFFLINE_SCAN_INTERVAL_SECONDS)
        await self.client.async_stop_feedback_listener()

    async def _async_update_data(self) -> list[dict[str, Any]]:
        """Fetch devices from the gateway."""
        try:
            devices = await self.client.async_fetch_devices()

            if self._gateway_offline:
                _LOGGER.info(
                    "Gateway is back online, refreshing device state from gateway"
                )
                self._device_status_cache.clear()
                self._last_command_time.clear()
                self._gateway_offline = False
                # Back off to the normal (slow) poll interval now that push
                # feedback over Telnet is available again.
                self.update_interval = timedelta(seconds=SCAN_INTERVAL_SECONDS)

            # If feedback listener is not running, restart it
            if self.client._feedback_task is None or self.client._feedback_task.done():
                _LOGGER.info("Starting Telnet feedback listener")
                try:
                    await self.client.async_start_feedback_listener()
                except Exception as err:
                    _LOGGER.debug("Failed to start feedback listener: %s", err)

            # Between polls, merge cached feedback/optimistic updates over HTTP status
            if self._device_status_cache:
                for device in devices:
                    address = device.get("ADDRESS")
                    if address and address in self._device_status_cache:
                        cached_status = self._device_status_cache[address]
                        device_status = device.get("STATUS", {})

                        merged_status = device_status.copy()
                        merged_status.update(cached_status)
                        device["STATUS"] = merged_status

            _LOGGER.debug("Successfully fetched %d devices from gateway", len(devices))
            return devices
        except InvalidAuth as err:
            _LOGGER.error("Authentication failed, triggering reauth flow")
            raise ConfigEntryAuthFailed from err
        except (CannotConnect, CannotFetchDevices) as err:
            await self._async_mark_gateway_offline()
            _LOGGER.warning(
                "Cannot reach gateway: %s - will retry in %s seconds",
                err,
                SCAN_INTERVAL_SECONDS,
            )
            raise UpdateFailed(f"Cannot reach gateway: {err}") from err

    @callback
    @staticmethod
    def _as_int(value: Any) -> int | None:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @callback
    def async_apply_optimistic_status(
        self, address: str, updates: dict[str, Any]
    ) -> None:
        """Apply an assumed state right after a command and notify entities.

        Feedback for this device is ignored briefly so the gateway's echo of the
        old state doesn't make the UI flicker.
        """
        status: dict[str, Any] = {}
        for device in self.data or []:
            if device.get("ADDRESS") == address:
                status = dict(device.get("STATUS") or {})
                status.update(updates)
                device["STATUS"] = status
                break
        self._device_status_cache[address] = status
        self.record_command_sent(address)
        self.async_set_updated_data(self.data)

    def record_command_sent(self, address: str) -> None:
        """Record that a command was sent to a device."""
        self._last_command_time[address] = time.monotonic()
        _LOGGER.debug("Recorded command sent to %s at %s", address, self._last_command_time[address])

    @callback
    def _handle_feedback(self, feedback: dict[str, Any]) -> None:
        """Handle async feedback from the gateway."""
        _LOGGER.debug("=== FEEDBACK HANDLER CALLED === with: %s", feedback)
        
        # Support both ZONE and ZONES (gateway uses ZONES)
        zone = feedback.get("ZONE") or feedback.get("ZONES")
        label = feedback.get("LABEL")

        if not label:
            _LOGGER.debug("Feedback missing label: %s", feedback)
            return

        _LOGGER.debug("Looking for device with label=%s (zone=%s)", label, zone)

        # Find matching device by label (zone may not match during init).
        # Labels can repeat across zones and device types (a "Study" light and a
        # "Study" fan), so narrow by zone, then by the kind of values reported.
        candidates = [d for d in self.data or [] if d.get("LABEL") == label]
        if len(candidates) > 1 and zone:
            in_zone = [d for d in candidates if d.get("ZONE") == zone]
            candidates = in_zone or candidates
        if len(candidates) > 1:
            if "SPEED" in feedback or "DIRECTION" in feedback:
                wanted = "fan"
            elif any(k in feedback for k in ("BRIGHTNESS", "HUE", "SATURATION", "TEMPERATURE", "TEMP")):
                wanted = "light"
            else:
                wanted = None
            if wanted:
                typed = [d for d in candidates if d.get("CATEGORY") == wanted]
                candidates = typed or candidates

        matched = False
        for device in candidates:
            device_zone = device.get("ZONE")
            device_label = device.get("LABEL")
            
            _LOGGER.debug(
                "Checking device: zone=%s, label=%s, address=%s",
                device_zone,
                device_label,
                device.get("ADDRESS"),
            )

            # Match by label only - zone might not be set correctly during init
            if device_label == label:
                matched = True
                address = device.get("ADDRESS")
                if not address:
                    _LOGGER.debug("Device matched but has no address")
                    continue

                # Check if we should ignore feedback due to recent command
                current_time = time.monotonic()
                last_command_time = self._last_command_time.get(address, 0)
                time_since_command = current_time - last_command_time
                
                if time_since_command < FEEDBACK_IGNORE_DURATION:
                    _LOGGER.debug(
                        "Ignoring feedback for %s - command sent %.2fs ago (within %.1fs ignore window)",
                        address,
                        time_since_command,
                        FEEDBACK_IGNORE_DURATION,
                    )
                    break

                # Update zone if feedback provides it and device has default
                if zone and device_zone == "Default" and zone != "Default":
                    device["ZONE"] = zone
                    _LOGGER.debug("Updated device %s zone from %s to %s", address, device_zone, zone)

                # Update status cache
                status = device.get("STATUS", {}).copy()
                status_changed = False
                
                if "ON" in feedback:
                    # Handle both boolean and string "true"/"false"
                    on_value = feedback["ON"]
                    new_on = on_value.lower() == "true" if isinstance(on_value, str) else bool(on_value)
                    if status.get("ON") != new_on:
                        status["ON"] = new_on
                        status_changed = True
                        
                if "BRIGHTNESS" in feedback:
                    new_brightness = (
                        int(feedback["BRIGHTNESS"])
                        if isinstance(feedback["BRIGHTNESS"], str)
                        else feedback["BRIGHTNESS"]
                    )
                    # Only update if brightness changed by more than 1 (avoid rounding oscillation)
                    old_brightness = status.get("BRIGHTNESS", 0)
                    # Ensure old_brightness is an integer for comparison
                    if isinstance(old_brightness, str):
                        old_brightness = int(old_brightness)
                    if abs(new_brightness - old_brightness) > 1:
                        status["BRIGHTNESS"] = new_brightness
                        status_changed = True
                        
                if "HUE" in feedback:
                    new_hue = (
                        int(feedback["HUE"])
                        if isinstance(feedback["HUE"], str)
                        else feedback["HUE"]
                    )
                    if status.get("HUE") != new_hue:
                        status["HUE"] = new_hue
                        status_changed = True
                        
                if "SATURATION" in feedback:
                    new_saturation = (
                        int(feedback["SATURATION"])
                        if isinstance(feedback["SATURATION"], str)
                        else feedback["SATURATION"]
                    )
                    if status.get("SATURATION") != new_saturation:
                        status["SATURATION"] = new_saturation
                        status_changed = True
                        
                if "TEMPERATURE" in feedback:
                    new_temp = (
                        int(feedback["TEMPERATURE"])
                        if isinstance(feedback["TEMPERATURE"], str)
                        else feedback["TEMPERATURE"]
                    )
                    if status.get("TEMPERATURE") != new_temp:
                        status["TEMPERATURE"] = new_temp
                        status_changed = True
                elif "TEMP" in feedback:
                    new_temp = (
                        int(feedback["TEMP"])
                        if isinstance(feedback["TEMP"], str)
                        else feedback["TEMP"]
                    )
                    if status.get("TEMPERATURE") != new_temp:
                        status["TEMPERATURE"] = new_temp
                        status_changed = True

                if "SPEED" in feedback:
                    try:
                        new_speed = int(feedback["SPEED"])
                    except (TypeError, ValueError):
                        new_speed = None
                    if new_speed is not None and self._as_int(status.get("SPEED")) != new_speed:
                        status["SPEED"] = new_speed
                        status_changed = True

                if "DIRECTION" in feedback:
                    new_direction = str(feedback["DIRECTION"]).upper()
                    if status.get("DIRECTION") != new_direction:
                        status["DIRECTION"] = new_direction
                        status_changed = True

                # Only update if something actually changed
                if status_changed:
                    self._device_status_cache[address] = status
                    device["STATUS"] = status

                    _LOGGER.debug(
                        "Updated status for %s (%s/%s) from feedback: %s",
                        address,
                        zone or device_zone,
                        label,
                        status,
                    )

                    # Notify listeners without fetching from gateway
                    self.async_set_updated_data(self.data)
                else:
                    _LOGGER.debug(
                        "Ignoring feedback for %s - no significant change (brightness diff <= 1)",
                        address,
                    )
                break
        
        if not matched:
            available_devices = [
                (d.get("ZONE"), d.get("LABEL"), d.get("ADDRESS"))
                for d in (self.data or [])
            ]
            _LOGGER.debug(
                "No device matched feedback label=%s. Available devices: %s",
                label,
                available_devices,
            )
