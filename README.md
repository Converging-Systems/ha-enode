# E-Node Lighting Gateway for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Validate](https://github.com/Converging-Systems/ha-enode/actions/workflows/validate.yml/badge.svg)](https://github.com/Converging-Systems/ha-enode/actions/workflows/validate.yml)

Local control of lights and fans behind a Converging Systems **e-Node** gateway.

## Features

- Automatic discovery of gateways via SSDP
- Setup and options entirely from the UI (no YAML)
- Lights: on/off and dimming, tunable white (CCT), colour (HSV) and colour + tunable white
- Fans: on/off, variable speed and airflow direction (down = forward, up = reverse)
- Instant state updates through the gateway's Telnet feedback channel, with HTTP polling as backup
- Automatic recovery when the gateway reboots

## Requirements

- Home Assistant 2025.8 or newer (2026.3 or newer to show the integration icon)
- An e-Node gateway on the same network, with its HTTP and Telnet ports reachable
- An e-Node with firmware greater than 3.X.X and hardware greater that 5.7

## Installation

### HACS (recommended)

[![Open your Home Assistant instance and open this repository inside HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Converging-Systems&repository=ha-enode&category=integration)

Or manually:

1. In Home Assistant, open **HACS**, then the ⋮ menu, then **Custom repositories**.
2. Add `https://github.com/Converging-Systems/ha-enode` with type **Integration**.
3. Search for **E-Node Lighting Gateway**, download it, and restart Home Assistant.

### Manual

Copy `custom_components/cs_enode` into your Home Assistant `config/custom_components/` folder and restart.

## Configuration

Discovered gateways appear under **Settings → Devices & services**. To add one by hand, choose **Add integration → E-Node lighting gateway** and enter:

| Field | Default | Notes |
|---|---|---|
| Host | | IP address or hostname of the gateway |
| HTTP port | 80 | Used to read the device list |
| Telnet port | 23 | Used for control and live feedback |
| Telnet username | `Telnet 1` | Response to the gateway's `user` prompt |
| Telnet password | `Password 1` | Response to the gateway's `Password` prompt |
| Devices path | `/discover.json` | Change only if your gateway serves the list elsewhere (e.g. `/api/devices`); also editable later under **Configure** |

## Troubleshooting

Enable debug logging:

```yaml
logger:
  logs:
    custom_components.cs_enode: debug
```

Then reproduce the problem and attach the log to an [issue](https://github.com/Converging-Systems/ha-enode/issues).

## License

[MIT](LICENSE)
