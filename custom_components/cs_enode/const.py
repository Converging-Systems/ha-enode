"""Constants for the E-Node lighting gateway integration."""

from __future__ import annotations

DOMAIN = "cs_enode"

# Config entry keys
CONF_TELNET_PORT = "telnet_port"
CONF_HTTP_PORT = "http_port"
DEFAULT_HTTP_PORT = 80
DEFAULT_TELNET_PORT = 23
DEFAULT_DEVICES_PATH = "/devices.json"
# Paths to try when primary returns empty or fails (e.g. e-Node 4100 may use different path)
DEVICES_PATH_FALLBACKS = ("/devices.json", "/api/devices", "/json", "/Devices.json")
CONF_DEVICES_PATH = "devices_path"

# Telnet auth (per spec: respond "Telnet 1" / "Password 1" - user-configurable)
DEFAULT_USERNAME = "Telnet 1"
DEFAULT_PASSWORD = "Password 1"

# Device control types from gateway JSON
CONTROL_V = "V"  # On/Off + Dim
CONTROL_VT = "VT"  # Tunable white (CCT)
CONTROL_HSV = "HSV"  # Hue, Saturation, Brightness
CONTROL_HSVT = "HSVT"  # Color + tunable white

# Brightness range per spec
BRIGHTNESS_MIN = 0
BRIGHTNESS_MAX = 240

# Hue range per spec (0-240 maps to 0=red, 40=yellow, 80=green, 120=cyan, 160=blue, 200=magenta)
HUE_MAX = 240
SATURATION_MAX = 240

# Polling when no push updates (increased since we have async feedback)
SCAN_INTERVAL_SECONDS = 120
# Faster polling while the gateway is offline so recovery does not wait a full
# scan interval (SSDP NOTIFY is unreliable for repeated reconnects because HA
# caches advertisements for max-age and this gateway does not change BOOTID).
OFFLINE_SCAN_INTERVAL_SECONDS = 300

# SSDP (must match manifest.json nt for NOTIFY matching)
SSDP_NT = "urn:schemas-upnp-org:device:eNode:2"
# Delay after SSDP NOTIFY before HTTP refresh (gateway HTTP may lag boot)
SSDP_RECOVERY_DELAY_SECONDS = 3
# Ignore duplicate NOTIFY announcements within this window
SSDP_REFRESH_DEBOUNCE_SECONDS = 30

# Fans (discover.json: CATEGORY "fan", CONTROL "FAN", STATUS ON / SPEED 0-240 / DIRECTION UP|DOWN)
CATEGORY_FAN = "fan"
CONTROL_FAN = "FAN"
FAN_SPEED_MAX = 240
FAN_DIRECTION_UP = "UP"
FAN_DIRECTION_DOWN = "DOWN"
# Telnet command words for fans, sent as  #<ADDRESS>.<CLASS>=<CMD>[,<value>];
# e.g. #1.33.0.FAN=SPEED,120;   #1.33.0.FAN=DIRECTION,UP;
# Change these if the gateway protocol uses different words.
FAN_CMD_ON = "ON"
FAN_CMD_OFF = "OFF"
FAN_CMD_SPEED = "SPEED"
FAN_CMD_DIRECTION = "DIRECTION"
