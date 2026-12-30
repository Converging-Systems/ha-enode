"""Client for E-Node lighting gateway (Telnet and HTTP)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import logging
import urllib.parse
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant

from .const import (
    FAN_CMD_DIRECTION,
    FAN_CMD_OFF,
    FAN_CMD_ON,
    FAN_CMD_SPEED,
    FAN_SPEED_MAX,
    BRIGHTNESS_MAX,
    DEFAULT_DEVICES_PATH,
    DEVICES_PATH_FALLBACKS,
    HUE_MAX,
    SATURATION_MAX,
)
from .errors import CannotConnect, CannotFetchDevices, InvalidAuth

_LOGGER = logging.getLogger(__name__)

TELNET_TIMEOUT = 10
HTTP_TIMEOUT = 15
FEEDBACK_BUFFER_SIZE = 4096


async def _async_telnet_connect_and_auth(
    host: str,
    port: int,
    username: str,
    password: str,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Connect via Telnet and authenticate (async). Returns reader/writer on success."""
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=TELNET_TIMEOUT
        )
    except (OSError, asyncio.TimeoutError) as err:
        raise CannotConnect(f"Failed to connect to {host}:{port}") from err

    try:
        # Read initial prompt (User: or similar)
        initial = await asyncio.wait_for(reader.read(100), timeout=5)
        initial_str = initial.decode("utf-8", errors="replace").lower()
        
        if "user" not in initial_str and "login" not in initial_str:
            raise CannotConnect("Telnet: no user prompt")
        
        # Send username
        writer.write(username.encode("ascii") + b"\r\n")
        await writer.drain()
        
        # Read password prompt
        pwd_prompt = await asyncio.wait_for(reader.read(100), timeout=5)
        pwd_str = pwd_prompt.decode("utf-8", errors="replace").lower()
        
        if "password" not in pwd_str:
            raise CannotConnect("Telnet: no password prompt")
        
        # Send password
        writer.write(password.encode("ascii") + b"\r\n")
        await writer.drain()
        
        # Read connection confirmation
        confirm = await asyncio.wait_for(reader.read(100), timeout=5)
        confirm_str = confirm.decode("utf-8", errors="replace").lower()
        
        if "connected" not in confirm_str and "ok" not in confirm_str and "welcome" not in confirm_str:
            raise InvalidAuth("Telnet: authentication failed")
        
        return reader, writer
        
    except asyncio.TimeoutError as err:
        writer.close()
        await writer.wait_closed()
        raise CannotConnect("Telnet: authentication timeout") from err
    except Exception:
        writer.close()
        await writer.wait_closed()
        raise


async def _async_telnet_send_command(
    host: str,
    port: int,
    username: str,
    password: str,
    command: str,
) -> None:
    """Send a single Telnet command (connect, auth, send, disconnect). Async."""
    reader, writer = await _async_telnet_connect_and_auth(host, port, username, password)
    try:
        _LOGGER.debug("Sending one-off Telnet command to %s:%s: %s", host, port, command)
        # Send command
        writer.write(command.encode("ascii") + b"\r\n")
        await writer.drain()
       
        # Wait briefly for any response
        try:
            await asyncio.wait_for(reader.read(100), timeout=1)
        except asyncio.TimeoutError:
             pass  # No response expected for commands
            
    finally:
        writer.close()
        await writer.wait_closed()


async def _fetch_devices_at_path(
    session: aiohttp.ClientSession,
    host: str,
    port: int,
    path: str,
) -> list[dict[str, Any]] | None:
    """Fetch devices from a single path. Returns None on empty/failure so caller can try next."""
    url = f"http://{host}:{port}{path}"
    try:
        async with session.get(
            url, timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
        ) as resp:
            if resp.status != 200:
                return None
            body = await resp.read()
            if not body or not body.strip():
                return None
            data = json.loads(body.decode("utf-8", errors="replace"))
    except TimeoutError as err:
        # aiohttp's total timeout raises TimeoutError, not ClientError. A gateway
        # that doesn't answer won't answer the fallback paths either, so report
        # it as offline now instead of waiting out every path.
        raise CannotConnect(f"Gateway at {host}:{port} did not respond") from err
    except (aiohttp.ClientError, json.JSONDecodeError):
        return None

    devices = data.get("DEVICES") if isinstance(data, dict) else None
    if not isinstance(devices, list):
        return None
    
    _LOGGER.debug("Fetched %d devices from %s", len(devices), path)
    # Ensure each device has a ZONE field (use ZONES if available, fallback to Default)
    # Also ensure STATUS fields are properly structured
    for device in devices:
        if isinstance(device, dict):
            # Handle ZONE/ZONES field
            if "ZONE" not in device:
                device["ZONE"] = device.get("ZONES", "Default")
            
            # Log device info for debugging
            _LOGGER.debug(
                "Device: label=%s, zone=%s, address=%s, status=%s",
                device.get("LABEL"),
                device.get("ZONE"),
                device.get("ADDRESS"),
                device.get("STATUS"),
            )
            
            # Ensure STATUS is a dict and has all necessary fields
            if "STATUS" not in device or not isinstance(device.get("STATUS"), dict):
                device["STATUS"] = {}
            
            # Make sure STATUS has at least ON and BRIGHTNESS
            status = device["STATUS"]
            if "ON" not in status:
                status["ON"] = False
            if "BRIGHTNESS" not in status:
                status["BRIGHTNESS"] = 0
    
    return devices


async def _fetch_enode_mkiv_devices(
    session: aiohttp.ClientSession,
    host: str,
    port: int,
) -> list[dict[str, Any]] | None:
    """Fetch devices from e-Node MKIV (4100) using cs_controls.json."""
    try:
        controls_url = f"http://{host}:{port}/cs_controls.json"
        async with session.get(
            controls_url, timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
        ) as resp:
            if resp.status != 200:
                return None
            controls_data = json.loads(await resp.text())
        
        status_url = f"http://{host}:{port}/cs_controls_status.json"
        async with session.get(
            status_url, timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
        ) as resp:
            if resp.status != 200:
                status_data = {"STATUS": []}
            else:
                status_data = json.loads(await resp.text())
        
        devices = []
        controls = controls_data.get("CONTROLS", [])
        statuses = status_data.get("STATUS", [])
        
        _LOGGER.debug("Fetching e-Node MKIV devices: %d controls, %d statuses", len(controls), len(statuses))
        
        # Build a lookup map for statuses by label for better matching
        status_by_label = {}
        for status_item in statuses:
            if isinstance(status_item, dict) and "LABEL" in status_item:
                status_by_label[status_item["LABEL"]] = status_item
                _LOGGER.debug(
                    "Status map: label=%s, zone=%s",
                    status_item.get("LABEL"),
                    status_item.get("ZONES") or status_item.get("ZONE"),
                )
        
        for idx, control in enumerate(controls):
            if not isinstance(control, dict):
                continue
            
            address = control.get("ADDRESS")
            device_class = control.get("CLASS", "LED")
            label = control.get("LABEL", f"Device {idx + 1}")
            
            if not address:
                continue
            
            # Determine control type based on available commands
            control_type = "V"  # Default: on/off + dim
            has_cct = control.get("NAME") == "CCT" or control.get("COMMAND") == "CCT"
            has_hue = any(
                s.get("COMMAND") == "HUE" 
                for s in control.get("SLIDERS", []) 
                if isinstance(s, dict)
            )
            
            if has_hue:
                control_type = "HSV"
            elif has_cct:
                control_type = "VT"
            
            # Get status by matching label first, then fall back to index
            status = {}
            zone = "Default"  # Default zone
            
            # Try to match by label first (more reliable)
            if label in status_by_label:
                status = status_by_label[label]
                # Get zone from status (e-Node MKIV uses ZONES in status)
                zone = status.get("ZONES") or status.get("ZONE") or control.get("ZONE", "Default")
                _LOGGER.debug(
                    "Matched device %s by label, zone=%s (from status)",
                    label,
                    zone,
                )
            elif idx < len(statuses) and isinstance(statuses[idx], dict):
                # Fallback to index-based matching
                status = statuses[idx]
                zone = status.get("ZONES") or status.get("ZONE") or control.get("ZONE", "Default")
                _LOGGER.debug(
                    "Matched device %s by index %d, zone=%s (from status)",
                    label,
                    idx,
                    zone,
                )
            else:
                # Fallback to control zone
                zone = control.get("ZONE", "Default")
                _LOGGER.debug(
                    "No status match for device %s, using zone=%s (from control or default)",
                    label,
                    zone,
                )
            
            # Convert to expected format
            device = {
                "ADDRESS": address,
                "CLASS": device_class,
                "LABEL": label,
                "CONTROL": control_type,
                "CATEGORY": "light",
                "ZONE": zone,
                "STATUS": {
                    "ON": status.get("ON", False),
                    "BRIGHTNESS": status.get("BRIGHTNESS", 0),
                },
            }
            
            # Add CCT range if available
            if has_cct and "RANGE" in control:
                range_parts = control["RANGE"].split(".")
                if len(range_parts) == 2:
                    device["WARM"] = int(range_parts[0])
                    device["COOL"] = int(range_parts[1])
            
            devices.append(device)
        
        _LOGGER.debug("Converted %d e-Node MKIV controls to devices", len(devices))
        return devices if devices else None
        
    except TimeoutError as err:
        raise CannotConnect(f"Gateway at {host}:{port} did not respond") from err
    except (aiohttp.ClientError, json.JSONDecodeError) as err:
        _LOGGER.debug("Failed to fetch e-Node MKIV devices: %s", err)
        return None


async def async_fetch_devices(
    session: aiohttp.ClientSession,
    host: str,
    port: int,
    path: str = DEFAULT_DEVICES_PATH,
) -> list[dict[str, Any]]:
    """Fetch the devices JSON from the gateway over HTTP. Tries fallback paths on empty/failure."""
    # First try discover.json (most common for newer e-Node devices)
    result = await _fetch_devices_at_path(session, host, port, "/discover.json")
    if result is not None:
        return result
    
    # Try e-Node MKIV (4100) format
    #result = await _fetch_enode_mkiv_devices(session, host, port)
    #if result is not None:
       # return result
    
    # Fall back to standard devices.json format and other paths
    path = path.strip() or DEFAULT_DEVICES_PATH
    paths_to_try = (path,) + tuple(
        p for p in DEVICES_PATH_FALLBACKS if p != path and p != "/discover.json"
    )
    for try_path in paths_to_try:
        result = await _fetch_devices_at_path(session, host, port, try_path)
        if result is not None:
            return result
    
    raise CannotFetchDevices(
        "Empty or invalid reply from gateway at all tried paths "
        f"({', '.join(paths_to_try)}), discover.json, and cs_controls.json. "
        "Check if the e-Node exposes a devices JSON endpoint (e.g. from its web UI)."
    )


async def async_test_telnet_auth(
    hass: HomeAssistant,
    host: str,
    port: int,
    username: str,
    password: str,
) -> None:
    """Test Telnet connection and authentication (async)."""
    try:
        reader, writer = await _async_telnet_connect_and_auth(host, port, username, password)
        writer.close()
        await writer.wait_closed()
    except (OSError, ConnectionError) as err:
        raise CannotConnect(f"Telnet connection failed: {err}") from err


class EnodeGatewayClient:
    """Client for E-Node gateway: HTTP for device list, Telnet or REST for commands."""

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        *,
        http_port: int = 80,
        telnet_port: int = 23,
        username: str = "Telnet 1",
        password: str = "Password 1",
        devices_path: str = DEFAULT_DEVICES_PATH,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        """Initialize the client."""
        self._hass = hass
        self._host = host
        self._http_port = http_port
        self._telnet_port = telnet_port
        self._username = username
        self._password = password
        self._devices_path = devices_path
        self._session = session
        self._own_session = session is None
        self._feedback_callbacks: list[Callable[[dict[str, Any]], None]] = []
        self._feedback_task: asyncio.Task | None = None
        self._feedback_reader: asyncio.StreamReader | None = None
        self._feedback_writer: asyncio.StreamWriter | None = None
        self._feedback_reconnect_enabled = True

    async def _get_session(self) -> aiohttp.ClientSession:
        """Return aiohttp session (own or injected)."""
        if self._session is not None:
            return self._session
        return aiohttp.ClientSession()

    async def async_fetch_devices(self) -> list[dict[str, Any]]:
        """Fetch the list of devices (lights) from the gateway."""
        session = await self._get_session()
        return await async_fetch_devices(
            session, self._host, self._http_port, self._devices_path
        )

    async def async_send_telnet_command(self, command: str, address: str | None = None) -> None:
        """Send a single command over Telnet (async feedback will update state)."""
        # Try to use the persistent feedback connection if available
        if (
            self._feedback_writer is not None
            and not self._feedback_writer.is_closing()
        ):
            try:
                # Send command
                self._feedback_writer.write(command.encode("ascii") + b"\r\n")
                await self._feedback_writer.drain()
                _LOGGER.debug(">>> Sent command via persistent connection: %s", command)
                # Don't wait for response - async feedback listener will handle updates
                return
            except Exception as err:
                _LOGGER.debug("Failed to send via persistent connection: %s", err)
        
        # Fall back to async Telnet
        await _async_telnet_send_command(
            self._host,
            self._telnet_port,
            self._username,
            self._password,
            command,
        )

    def _build_telnet_command(
        self,
        address: str,
        device_class: str,
        cmd: str,
        value: str | int | None = None,
    ) -> str:
        """Build Telnet command: #[ADDRESS].[CLASS]=[COMMAND],value;"""
        # Address format from JSON is e.g. "1.1.0", class is e.g. "LED"
        part = f"{address}.{device_class}={cmd}"
        if value is not None:
            part += f",{value}"
        return f"#{part};"

    async def async_send_cgi_command(self, command: str) -> None:
        """Send command via HTTP CGI - command accepted if HTTP 200 returned."""
        session = await self._get_session()
        # URL encode the command
        encoded_cmd = urllib.parse.quote(command, safe='')
        url = f"http://{self._host}:{self._http_port}/cs_bus.cgi?{encoded_cmd}"
        
        try:
            async with session.get(
                url, timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
            ) as resp:
                status = resp.status
                # Consume the response body
                try:
                    await resp.text()
                except Exception:
                    pass  # Ignore errors reading empty body
                
                if status != 200:
                    raise CannotConnect(f"CGI command failed with status {status}")
            
            # Command sent successfully
            _LOGGER.debug("CGI command sent: %s", command)
            
        except CannotConnect:
            raise
        except asyncio.TimeoutError as err:
            # Timeout errors
            raise CannotConnect(f"CGI timeout: {str(err)}") from err
        except aiohttp.ClientError as err:
            # Check if it's the weird response object exception
            err_str = str(err)
            if "RawResponseMessage" in err_str or "version=HttpVersion" in err_str:
                # This is the weird response object exception - ignore it, command was sent
                _LOGGER.debug("CGI command sent (ignoring response object exception): %s", command)
                return
            # Real network/connection error
            raise CannotConnect(f"CGI connection error: {err_str}") from err
        except Exception as err:
            # Any other exception
            err_str = str(err)
            if "RawResponseMessage" in err_str or not err_str:
                # This is the weird response object exception - ignore it, command was sent
                _LOGGER.debug("CGI command sent (ignoring response object exception): %s", command)
                return
            # Real error
            _LOGGER.error("Unexpected CGI error: %s (type: %s)", err, type(err).__name__)
            raise CannotConnect(f"CGI error: {err_str}") from err

    async def async_set_brightness(self, address: str, device_class: str, value: int) -> None:
        """Set brightness (0-240) via SET command."""
        value = max(0, min(BRIGHTNESS_MAX, value))
        cmd = self._build_telnet_command(address, device_class, "SET", value)
        await self.async_send_telnet_command(cmd, address)

    async def async_turn_on(self, address: str, device_class: str) -> None:
        """Turn light on."""
        cmd = self._build_telnet_command(address, device_class, "ON")
        await self.async_send_telnet_command(cmd, address)

    async def async_turn_off(self, address: str, device_class: str) -> None:
        """Turn light off."""
        cmd = self._build_telnet_command(address, device_class, "OFF")
        await self.async_send_telnet_command(cmd, address)

    async def async_toggle(self, address: str, device_class: str) -> None:
        """Toggle light."""
        cmd = self._build_telnet_command(address, device_class, "TOGGLE")
        await self.async_send_telnet_command(cmd, address)

    async def async_set_cct(
        self,
        address: str,
        device_class: str,
        temperature_kelvin: int,
        brightness: int,
    ) -> None:
        """Set CCT: temperature (K) and brightness (0-240)."""
        brightness = max(0, min(BRIGHTNESS_MAX, brightness))
        cmd = self._build_telnet_command(
            address, device_class, f"CCT,{temperature_kelvin}.{brightness}"
        )
        await self.async_send_telnet_command(cmd, address)

    async def async_set_hsv(
        self,
        address: str,
        device_class: str,
        hue: int,
        saturation: int,
        brightness: int,
    ) -> None:
        """Set HSV (hue 0-240, saturation 0-240, brightness 0-240)."""
        hue = max(0, min(HUE_MAX, hue))
        saturation = max(0, min(SATURATION_MAX, saturation))
        brightness = max(0, min(BRIGHTNESS_MAX, brightness))
        cmd = self._build_telnet_command(
            address, device_class, f"HSV,{hue}.{saturation}.{brightness}"
        )
        await self.async_send_telnet_command(cmd, address)

    async def async_set_hue(self, address: str, device_class: str, hue: int) -> None:
        """Set hue only (0-240)."""
        hue = max(0, min(HUE_MAX, hue))
        cmd = self._build_telnet_command(address, device_class, "HUE", hue)
        await self.async_send_telnet_command(cmd, address)

    async def async_set_saturation(
        self, address: str, device_class: str, value: int
    ) -> None:
        """Set saturation (0-240). SAT in spec."""
        value = max(0, min(SATURATION_MAX, value))
        cmd = self._build_telnet_command(address, device_class, "SAT", value)
        await self.async_send_telnet_command(cmd, address)

    async def async_fan_turn_on(self, address: str, device_class: str) -> None:
        """Turn a fan on at its last speed."""
        cmd = self._build_telnet_command(address, device_class, FAN_CMD_ON)
        await self.async_send_telnet_command(cmd, address)

    async def async_fan_turn_off(self, address: str, device_class: str) -> None:
        """Turn a fan off."""
        cmd = self._build_telnet_command(address, device_class, FAN_CMD_OFF)
        await self.async_send_telnet_command(cmd, address)

    async def async_fan_set_speed(
        self, address: str, device_class: str, speed: int
    ) -> None:
        """Set fan speed (0-240)."""
        speed = max(0, min(FAN_SPEED_MAX, speed))
        cmd = self._build_telnet_command(address, device_class, FAN_CMD_SPEED, speed)
        await self.async_send_telnet_command(cmd, address)

    async def async_fan_set_direction(
        self, address: str, device_class: str, direction: str
    ) -> None:
        """Set fan direction (UP or DOWN)."""
        cmd = self._build_telnet_command(
            address, device_class, FAN_CMD_DIRECTION, direction
        )
        await self.async_send_telnet_command(cmd, address)

    async def close(self) -> None:
        """Close owned session if any."""
        await self.async_stop_feedback_listener()
        if self._own_session and self._session is not None:
            await self._session.close()
            self._session = None

    def register_feedback_callback(
        self, callback: Callable[[dict[str, Any]], None]
    ) -> None:
        """Register a callback for async feedback updates."""
        if callback not in self._feedback_callbacks:
            self._feedback_callbacks.append(callback)

    def unregister_feedback_callback(
        self, callback: Callable[[dict[str, Any]], None]
    ) -> None:
        """Unregister a feedback callback."""
        if callback in self._feedback_callbacks:
            self._feedback_callbacks.remove(callback)

    async def async_start_feedback_listener(self) -> None:
        """Start listening for async feedback from the gateway."""
        if self._feedback_task is not None and not self._feedback_task.done():
            return

        self._feedback_reconnect_enabled = True
        await self._async_open_feedback_connection()

    async def _async_open_feedback_connection(self) -> None:
        """Open the feedback connection and start the listener task.

        Unlike async_start_feedback_listener, this never re-enables reconnects,
        so a reconnect attempt can't undo a stop that happened in the meantime.
        """
        try:
            self._feedback_reader, self._feedback_writer = (
                await asyncio.open_connection(self._host, self._telnet_port)
            )
            self._feedback_task = asyncio.create_task(self._feedback_listener_loop())
            _LOGGER.info("Started async feedback listener for %s:%s", self._host, self._telnet_port)
        except (OSError, ConnectionError) as err:
            _LOGGER.warning("Failed to start feedback listener: %s", err)
            self._feedback_reader = None
            self._feedback_writer = None

    async def async_stop_feedback_listener(self) -> None:
        """Stop the feedback listener."""
        self._feedback_reconnect_enabled = False

        if self._feedback_task is not None:
            self._feedback_task.cancel()
            try:
                await self._feedback_task
            except asyncio.CancelledError:
                pass
            self._feedback_task = None

        if self._feedback_writer is not None:
            try:
                self._feedback_writer.close()
                await self._feedback_writer.wait_closed()
            except Exception:  # noqa: S110
                pass
            self._feedback_writer = None
            self._feedback_reader = None

    async def _feedback_listener_loop(self) -> None:
        """Listen for async feedback messages from the gateway."""
        if self._feedback_reader is None or self._feedback_writer is None:
            return

        try:
            # Try to authenticate (may not be needed for feedback connection)
            try:
                await asyncio.wait_for(
                    self._authenticate_feedback_connection(), timeout=5
                )
            except asyncio.TimeoutError:
                _LOGGER.debug(
                    "No authentication prompts received, proceeding to listen for feedback"
                )

            # Check if connection is still valid after authentication
            if self._feedback_reader is None or self._feedback_writer is None:
                _LOGGER.debug("Connection lost during authentication")
                return

            _LOGGER.debug("Feedback listener authenticated and ready")

            buffer = ""
            last_data_time = asyncio.get_event_loop().time()

            while True:
                try:
                    # Read with short timeout for responsiveness
                    data = await asyncio.wait_for(
                        self._feedback_reader.read(FEEDBACK_BUFFER_SIZE),
                        timeout=1.0  # Short timeout for quick response to commands
                    )
                except asyncio.TimeoutError:
                    # No data for 1 second, check if connection is still alive
                    current_time = asyncio.get_event_loop().time()
                    if current_time - last_data_time > 300:
                        _LOGGER.debug("No feedback received for 5 minutes, connection may be idle")
                        last_data_time = current_time  # Reset to avoid spam
                    continue

                if not data:
                    _LOGGER.info("Feedback connection closed by gateway, will reconnect")
                    break

                last_data_time = asyncio.get_event_loop().time()
                decoded = data.decode("utf-8", errors="replace")
                _LOGGER.debug("<<< Received data: %s", decoded[:200])
                buffer += decoded

                # Process complete JSON messages (start with "{")
                while "{" in buffer:
                    start_idx = buffer.index("{")
                    buffer = buffer[start_idx:]

                    # Try to find complete JSON object
                    try:
                        # Find matching closing brace
                        brace_count = 0
                        end_idx = -1
                        for i, char in enumerate(buffer):
                            if char == "{":
                                brace_count += 1
                            elif char == "}":
                                brace_count -= 1
                                if brace_count == 0:
                                    end_idx = i + 1
                                    break

                        if end_idx == -1:
                            # Incomplete JSON, wait for more data
                            break

                        json_str = buffer[:end_idx]
                        buffer = buffer[end_idx:]

                        # Parse and process the feedback
                        feedback = json.loads(json_str)
                        self._process_feedback(feedback)

                    except json.JSONDecodeError as err:
                        _LOGGER.debug("JSON decode error: %s, buffer: %s", err, buffer[:100])
                        # Invalid JSON, skip this character and continue
                        buffer = buffer[1:]
                        continue

        except asyncio.CancelledError:
            raise
        except Exception as err:
            _LOGGER.warning("Error in feedback listener: %s - will retry", err)
        finally:
            # Clear old connection state
            if self._feedback_writer is not None:
                try:
                    self._feedback_writer.close()
                    await self._feedback_writer.wait_closed()
                except Exception:  # noqa: S110
                    pass
            self._feedback_reader = None
            self._feedback_writer = None
            # Keep self._feedback_task pointing at this task until the reconnect
            # is done, so async_stop_feedback_listener can still cancel it while
            # it waits below.

            if not self._feedback_reconnect_enabled:
                _LOGGER.debug("Feedback listener stopped, not reconnecting")
                return

            # Attempt to reconnect after a short delay
            _LOGGER.debug("Feedback listener loop ended, will reconnect in 5 seconds")
            await asyncio.sleep(5)
            # A stop may have happened during the wait.
            if not self._feedback_reconnect_enabled:
                _LOGGER.debug("Feedback listener stopped during reconnect delay")
                return
            try:
                await self._async_open_feedback_connection()
            except Exception as err:
                _LOGGER.debug("Failed to reconnect feedback listener: %s - will retry on next poll", err)


    async def _authenticate_feedback_connection(self) -> None:
        """Authenticate the feedback Telnet connection."""
        if self._feedback_reader is None or self._feedback_writer is None:
            return

        try:
            # Read any initial data (prompts, welcome messages, etc.)
            initial_data = b""
            try:
                # Collect data for up to 2 seconds
                while True:
                    chunk = await asyncio.wait_for(
                        self._feedback_reader.read(1024), timeout=0.5
                    )
                    if not chunk:
                        break
                    initial_data += chunk
            except asyncio.TimeoutError:
                pass

            initial_text = initial_data.decode("utf-8", errors="replace").lower()
            _LOGGER.debug("Initial connection data: %s", initial_data[:200])

            # Check if we need to authenticate
            if "user" in initial_text or "login" in initial_text:
                _LOGGER.debug("Sending username for authentication")
                self._feedback_writer.write(self._username.encode("ascii") + b"\r\n")
                await self._feedback_writer.drain()

                # Wait for password prompt
                try:
                    prompt = await asyncio.wait_for(
                        self._feedback_reader.read(1024), timeout=2
                    )
                    prompt_text = prompt.decode("utf-8", errors="replace").lower()
                    _LOGGER.debug("After username: %s", prompt[:100])
                    
                    if "password" in prompt_text:
                        _LOGGER.debug("Sending password for authentication")
                        self._feedback_writer.write(self._password.encode("ascii") + b"\r\n")
                        await self._feedback_writer.drain()

                        # Read response
                        response = await asyncio.wait_for(
                            self._feedback_reader.read(1024), timeout=2
                        )
                        _LOGGER.debug("After password: %s", response[:100])
                except asyncio.TimeoutError:
                    _LOGGER.debug("Timeout waiting for password prompt")

            _LOGGER.debug("Feedback connection ready")

        except Exception as err:
            _LOGGER.debug("Authentication attempt failed: %s", err)

    def _process_feedback(self, feedback: dict[str, Any]) -> None:
        """Process a feedback message and notify callbacks."""
        # Validate feedback has required fields
        if not isinstance(feedback, dict):
            return

        # Handle wrapped format: {"STATUS": [{"ZONES": "...", "LABEL": "...", ...}]}
        if "STATUS" in feedback and isinstance(feedback["STATUS"], list):
            for status_item in feedback["STATUS"]:
                if isinstance(status_item, dict):
                    self._process_single_feedback(status_item)
        else:
            # Handle direct format: {"ZONE": "...", "LABEL": "...", ...}
            self._process_single_feedback(feedback)

    def _process_single_feedback(self, feedback: dict[str, Any]) -> None:
        """Process a single feedback item."""
        # Support both ZONE and ZONES (gateway uses ZONES)
        zone = feedback.get("ZONE") or feedback.get("ZONES")
        label = feedback.get("LABEL")

        if not zone or not label:
            _LOGGER.debug("Ignoring feedback without ZONE or LABEL: %s", feedback)
            return

        _LOGGER.debug("Received feedback for %s/%s: %s", zone, label, feedback)

        # Notify all registered callbacks
        for callback in self._feedback_callbacks:
            try:
                callback(feedback)
            except Exception as err:
                _LOGGER.error("Error in feedback callback: %s", err)