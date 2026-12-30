"""Config flow for E-Node lighting gateway."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import aiohttp_client, config_validation as cv
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
import aiohttp

from .const import (
    CONF_DEVICES_PATH,
    CONF_HTTP_PORT,
    CONF_TELNET_PORT,
    DEFAULT_DEVICES_PATH,
    DEFAULT_HTTP_PORT,
    DEFAULT_PASSWORD,
    DEFAULT_TELNET_PORT,
    DEFAULT_USERNAME,
    DOMAIN,
)
from .client import async_fetch_devices, async_test_telnet_auth
from .errors import CannotConnect, InvalidAuth

# Masked input with a show/hide toggle, so the Telnet password isn't on screen.
_PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

# User-visible error messages (also in strings.json; used here so UI always shows text)
_ERROR_CANNOT_CONNECT = "Failed to connect to the gateway. Check host and ports."
_ERROR_INVALID_AUTH = "Invalid Telnet credentials."


def _host_from_ssdp_location(location: str | None) -> str | None:
    """Extract host from SSDP LOCATION URL."""
    if not location:
        return None
    try:
        parsed = urlparse(location)
        return parsed.hostname
    except Exception:
        return None


def _port_from_ssdp_location(location: str | None, default: int) -> int:
    """Extract port from SSDP LOCATION URL."""
    if not location:
        return default
    try:
        parsed = urlparse(location)
        if parsed.port is not None:
            return parsed.port
    except Exception:
        pass
    return default


async def _validate_telnet(
    hass,
    host: str,
    telnet_port: int,
    username: str,
    password: str,
) -> None:
    """Validate Telnet connection and auth. Raises on failure. Does not require device list."""
    await async_test_telnet_auth(hass, host, telnet_port, username, password)


async def _fetch_device_name(
    hass,
    host: str,
    http_port: int,
    devices_path: str,
) -> str:
    """Fetch device name from discover.json ZONES field. Falls back to host on error."""
    try:
        session = aiohttp_client.async_get_clientsession(hass)
        
        # Try to get ZONES from discover.json first (this is where zone info is typically found)
        discover_url = f"http://{host}:{http_port}/discover.json"
        try:
            async with session.get(discover_url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    
                    # Check DEVICES array for ZONES
                    devices = data.get("DEVICES", [])
                    if devices:
                        for device in devices:
                            zone = device.get("ZONES") or device.get("ZONE")
                            if zone and zone != "Default":
                                return zone
                    
                    # Check STATUS array for ZONES (some gateways put it there)
                    status_list = data.get("STATUS", [])
                    if status_list:
                        for status in status_list:
                            zone = status.get("ZONES") or status.get("ZONE")
                            if zone and zone != "Default":
                                return zone
        except Exception:
            pass
        
        # Fallback to devices_path if discover.json doesn't work
        url = f"http://{host}:{http_port}{devices_path or DEFAULT_DEVICES_PATH}"
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status == 200:
                data = await resp.json()
                
                # Check DEVICES array for ZONES
                devices = data.get("DEVICES", [])
                if devices:
                    for device in devices:
                        zone = device.get("ZONES") or device.get("ZONE")
                        if zone and zone != "Default":
                            return zone
                
                # Check STATUS array for ZONES (some gateways put it there)
                status_list = data.get("STATUS", [])
                if status_list:
                    for status in status_list:
                        zone = status.get("ZONES") or status.get("ZONE")
                        if zone and zone != "Default":
                            return zone
    except Exception:
        pass
    return host


class EnodeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle E-Node config flow."""

    VERSION = 1

    _discovered_host: str | None = None
    _discovered_http_port: int = DEFAULT_HTTP_PORT

    async def async_step_ssdp(
        self, discovery_info: SsdpServiceInfo
    ) -> ConfigFlowResult:
        """Handle SSDP discovery."""
        location = discovery_info.ssdp_location or discovery_info.ssdp_headers.get("location")
        host = _host_from_ssdp_location(location)
        if not host:
            return self.async_abort(reason="cannot_connect")

        self._discovered_host = host
        self._discovered_http_port = _port_from_ssdp_location(location, DEFAULT_HTTP_PORT)

        unique_id = discovery_info.ssdp_usn
        await self.async_set_unique_id(unique_id)
        # Already set up: follow the gateway if its IP changed, but keep the
        # user's ports and Telnet login. The port in the SSDP LOCATION URL belongs
        # to the UPnP description server and is 80 when the URL has none, so it
        # isn't reliable enough to overwrite a stored HTTP port.
        self._abort_if_unique_id_configured(updates={CONF_HOST: host})

        # Extract friendly name from SSDP upnp data for discovery UI
        friendly_name = discovery_info.upnp.get("friendlyName") if discovery_info.upnp else None
        if friendly_name:
            self.context["title_placeholders"] = {
                "name": friendly_name
            }

        return await self.async_step_user(user_input=None)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle user step (manual or from SSDP)."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            http_port = user_input.get(CONF_HTTP_PORT, DEFAULT_HTTP_PORT)
            telnet_port = user_input.get(CONF_TELNET_PORT, DEFAULT_TELNET_PORT)
            username = user_input.get(CONF_USERNAME, DEFAULT_USERNAME).strip()
            password = user_input.get(CONF_PASSWORD, DEFAULT_PASSWORD)

            devices_path = (user_input.get(CONF_DEVICES_PATH) or "").strip()
            try:
                await _validate_telnet(
                    self.hass, host, telnet_port, username, password
                )
            except InvalidAuth:
                errors["base"] = _ERROR_INVALID_AUTH
            except CannotConnect:
                errors["base"] = _ERROR_CANNOT_CONNECT

            if not errors:
                if not self.unique_id:
                    await self.async_set_unique_id(f"enode_{host}_{http_port}")
                self._abort_if_unique_id_configured()

                # Fetch device name from discover.json (ZONES field)
                device_name = await _fetch_device_name(
                    self.hass, host, http_port, devices_path
                )

                data: dict[str, Any] = {
                    CONF_HOST: host,
                    CONF_HTTP_PORT: http_port,
                    CONF_TELNET_PORT: telnet_port,
                    CONF_USERNAME: username,
                    CONF_PASSWORD: password,
                }
                if devices_path:
                    data[CONF_DEVICES_PATH] = devices_path
                return self.async_create_entry(title=device_name, data=data)

        data_schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=self._discovered_host or ""): str,
                vol.Optional(
                    CONF_HTTP_PORT,
                    default=self._discovered_http_port if self._discovered_host else DEFAULT_HTTP_PORT,
                ): cv.port,
                vol.Optional(CONF_TELNET_PORT, default=DEFAULT_TELNET_PORT): cv.port,
                vol.Optional(CONF_USERNAME, default=DEFAULT_USERNAME): str,
                vol.Required(CONF_PASSWORD, default=DEFAULT_PASSWORD): _PASSWORD_SELECTOR,
            }
        )

        return self.async_show_form(
            step_id="user",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauth: update Telnet credentials."""
        entry = self._get_reauth_entry()
        if entry is None:
            return self.async_abort(reason="reauth_entry_missing")
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauth with new credentials."""
        entry = self._get_reauth_entry()
        if entry is None:
            return self.async_abort(reason="reauth_entry_missing")

        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input.get(CONF_USERNAME, "").strip()
            password = user_input.get(CONF_PASSWORD, "")

            try:
                await async_test_telnet_auth(
                    self.hass,
                    entry.data[CONF_HOST],
                    entry.data.get(CONF_TELNET_PORT, DEFAULT_TELNET_PORT),
                    username,
                    password,
                )
            except InvalidAuth:
                errors["base"] = _ERROR_INVALID_AUTH
            except CannotConnect:
                errors["base"] = _ERROR_CANNOT_CONNECT

            if not errors:
                return self.async_update_reload_and_abort(
                    entry,
                    data={
                        **entry.data,
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                    },
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_USERNAME, default=entry.data.get(CONF_USERNAME, "")): str,
                    vol.Required(CONF_PASSWORD, default=""): _PASSWORD_SELECTOR,
                }
            ),
            errors=errors,
            description_placeholders={"host": entry.data[CONF_HOST]},
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> EnodeOptionsFlowHandler:
        """Return the options flow."""
        return EnodeOptionsFlowHandler()


class EnodeOptionsFlowHandler(OptionsFlowWithReload):
    """Options flow to set the devices JSON path (e.g. when gateway uses a different URL)."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage options: devices path override."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current = (
            self.config_entry.options.get(CONF_DEVICES_PATH)
            or self.config_entry.data.get(CONF_DEVICES_PATH)
            or ""
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_DEVICES_PATH, default=current): str,
                }
            ),
            description_placeholders={
                "host": self.config_entry.data.get(CONF_HOST, ""),
            },
        )