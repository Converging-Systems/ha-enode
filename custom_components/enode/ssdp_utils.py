"""SSDP helpers for E-Node gateway discovery and recovery."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo

from .config_flow import _host_from_ssdp_location
from .const import SSDP_NT

# Device types seen on the network (case variants included)
ENODE_DEVICE_TYPES = (
    SSDP_NT,
    "urn:schemas-upnp-org:device:enode:2",

)

ENODE_MANUFACTURER = "converging systems inc"

# SSDP callback match dicts (headers only; manufacturer is in UPnP description)
SSDP_CALLBACK_MATCHERS = (
    {"nt": SSDP_NT},
    {"st": SSDP_NT},
    {"nt": "urn:schemas-upnp-org:device:enode:2"},
    {"st": "urn:schemas-upnp-org:device:enode:2"},
)


def ssdp_bootid(service_info: SsdpServiceInfo) -> str | None:
    """Return UPnP BOOTID from SSDP headers, if present."""
    headers = service_info.ssdp_headers
    bootid = headers.get("BOOTID.UPNP.ORG")
    if bootid is None:
        bootid = headers.get("bootid.upnp.org")
    return str(bootid) if bootid is not None else None


def is_enode_gateway(service_info: SsdpServiceInfo) -> bool:
    """Return True if SSDP announcement is from an E-Node gateway."""
    st = (service_info.ssdp_st or "").lower()
    nt = (service_info.ssdp_nt or "").lower()
    for device_type in ENODE_DEVICE_TYPES:
        device_type_lower = device_type.lower()
        if st == device_type_lower or nt == device_type_lower:
            return True

    upnp = service_info.upnp or {}
    manufacturer = str(upnp.get("manufacturer", "")).lower()
    if manufacturer == ENODE_MANUFACTURER:
        return True

    device_type = str(upnp.get("deviceType", "")).lower()
    return "enode" in device_type


def _hosts_from_service_info(service_info: SsdpServiceInfo) -> set[str]:
    """Collect hostnames/IPs announced in SSDP locations."""
    hosts: set[str] = set()
    locations = set(service_info.ssdp_all_locations or ())
    if service_info.ssdp_location:
        locations.add(service_info.ssdp_location)
    for location in locations:
        host = _host_from_ssdp_location(location)
        if host:
            hosts.add(host.lower())
    return hosts


def ssdp_matches_entry(entry: ConfigEntry, service_info: SsdpServiceInfo) -> bool:
    """Return True if SSDP announcement is for this configured gateway."""
    if entry.unique_id and service_info.ssdp_usn == entry.unique_id:
        return True

    configured_host = str(entry.data.get(CONF_HOST, "")).strip().lower()
    if not configured_host:
        return False

    return configured_host in _hosts_from_service_info(service_info)
