"""E-Node lighting gateway integration."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components import ssdp
from homeassistant.components.ssdp import SsdpChange
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_DEVICES_PATH,
    CONF_HTTP_PORT,
    CONF_TELNET_PORT,
    DEFAULT_DEVICES_PATH,
    DEFAULT_HTTP_PORT,
    DEFAULT_TELNET_PORT,
    DOMAIN,
)
from .client import EnodeGatewayClient
from .coordinator import EnodeDataUpdateCoordinator
from .errors import CannotConnect, InvalidAuth
from .ssdp_utils import (
    SSDP_CALLBACK_MATCHERS,
    is_enode_gateway,
    ssdp_matches_entry,
)

_LOGGER = logging.getLogger(__name__)

type EnodeConfigEntry = ConfigEntry[EnodeDataUpdateCoordinator]

PLATFORMS = ["fan", "light"]
# Set up from the UI only; no YAML options.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

async def _async_setup_ssdp(hass: HomeAssistant) -> None:
    """Register SSDP listeners once for all configured gateways."""
    domain_data: dict[str, Any] = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("ssdp_registered"):
        return

    coordinators: dict[str, EnodeDataUpdateCoordinator] = domain_data.setdefault(
        "coordinators", {}
    )

    async def _async_ssdp_device_seen(
        service_info: SsdpServiceInfo, change: SsdpChange
    ) -> None:
        if change is SsdpChange.BYEBYE:
            return
        if not is_enode_gateway(service_info):
            return

        for entry_id, coordinator in list(coordinators.items()):
            entry = hass.config_entries.async_get_entry(entry_id)
            if entry is None:
                continue
            if not ssdp_matches_entry(entry, service_info):
                continue
            _LOGGER.debug(
                "SSDP NOTIFY matched entry %s (%s)",
                entry_id,
                entry.data.get("host"),
            )
            await coordinator.async_handle_ssdp_announcement(service_info, change)

    cancel_callbacks: list[Any] = []
    for match_dict in SSDP_CALLBACK_MATCHERS:
        cancel_callbacks.append(
            await ssdp.async_register_callback(
                hass, _async_ssdp_device_seen, match_dict
            )
        )

    def _async_cancel_ssdp() -> None:
        for cancel in cancel_callbacks:
            cancel()

    domain_data["ssdp_registered"] = True
    domain_data["cancel_ssdp"] = _async_cancel_ssdp


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the E-Node integration (no YAML)."""
    await _async_setup_ssdp(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EnodeConfigEntry) -> bool:
    """Set up E-Node from a config entry."""
    data = entry.data
    session = aiohttp_client.async_get_clientsession(hass)
    devices_path = (
        (entry.options.get(CONF_DEVICES_PATH) or data.get(CONF_DEVICES_PATH) or "").strip()
        or DEFAULT_DEVICES_PATH
    )
    client = EnodeGatewayClient(
        hass,
        data["host"],
        http_port=data.get(CONF_HTTP_PORT, DEFAULT_HTTP_PORT),
        telnet_port=data.get(CONF_TELNET_PORT, DEFAULT_TELNET_PORT),
        username=data.get(CONF_USERNAME, "Telnet 1"),
        password=data.get(CONF_PASSWORD, "Password 1"),
        devices_path=devices_path,
        session=session,
    )

    coordinator = EnodeDataUpdateCoordinator(hass, client, entry)
    entry.runtime_data = coordinator
    hass.data[DOMAIN]["coordinators"][entry.entry_id] = coordinator

    entry.async_on_unload(
        lambda: hass.data[DOMAIN]["coordinators"].pop(entry.entry_id, None)
    )

    try:
        await coordinator.async_config_entry_first_refresh()
    except InvalidAuth as err:
        raise ConfigEntryAuthFailed from err
    except (CannotConnect, UpdateFailed) as err:
        raise ConfigEntryNotReady from err

    # Start async feedback listener
    await coordinator._async_setup()

    async def _close_client(_: object) -> None:
        await coordinator.async_cancel_ssdp_recovery_refresh()
        await client.close()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _close_client)
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EnodeConfigEntry) -> bool:
    """Unload an E-Node config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok and entry.runtime_data is not None:
        await entry.runtime_data.async_cancel_ssdp_recovery_refresh()
        await entry.runtime_data.client.close()
    hass.data[DOMAIN]["coordinators"].pop(entry.entry_id, None)
    return unload_ok
