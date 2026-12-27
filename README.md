<p align="center">
  <img src="images/logo.png" alt="DellHA Logo" width="300" />
</p>

# Dell Projector Network Interface for Home Assistant

[![Validate](https://github.com/CaelanBorowiec/ha-dell-projector-network-control/actions/workflows/validate.yml/badge.svg)](https://github.com/CaelanBorowiec/ha-dell-projector-network-control/actions/workflows/validate.yml)
[![Lint](https://github.com/CaelanBorowiec/ha-dell-projector-network-control/actions/workflows/lint.yml/badge.svg)](https://github.com/CaelanBorowiec/ha-dell-projector-network-control/actions/workflows/lint.yml)
[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)

A Home Assistant integration for controlling compatible Dell projectors (7609WU, 1610HD, 4210X, 4220, 4310WX, 4320, S320wi, and others) over the
network, using the projector's built-in web management page instead of an RS232
cable. The 7609WU is also controlled over SNMP, which is faster. Dell never
documented the web interface, so it was reverse-engineered for this project. The
full write-up is in [docs/PROTOCOL.md](docs/PROTOCOL.md).

This integration works with any Dell projector that uses the "Web Management" interface with the `ATOP` cookie and MD5 challenge-response login.

## Supported Projectors

Originally developed on the **Dell 7609WU**, but the underlying web management interface is shared across a wide range of Dell projectors. The following models are known or highly likely to be supported:

- Dell 1209S
- Dell 1410X
- Dell 1510X
- Dell 1610HD
- Dell 3400MP
- Dell 4210X
- Dell 4220
- Dell 4310WX
- Dell 4320
- Dell 4610X
- Dell 7609WU
- Dell 7700HD
- Dell M110
- Dell M115HD
- Dell S300w
- Dell S320
- Dell S320wi
- Dell S500
- Dell S500wi
- Dell S510

If your Dell projector has an ethernet port or wireless module and a web interface that prompts for an "Admin Password" (defaulting to `admin`), it will likely work with this integration.

## What you get

Each projector becomes a device with the following entities:

| Entity | Type | Notes |
|---|---|---|
| Power | switch | Power ON / Power OFF |
| Blank screen | switch | hide/show the image |
| ECO mode | switch | ECO vs Full Power lamp mode |
| Source | select | VGA-A/B, S-Video, Composite, Component, DisplayPort, HDMI-A/B |
| Video mode | select | Presentation, Bright, Movie, sRGB, Custom |
| Aspect ratio | select | 1:1, 4:3, 16:9 |
| Projection mode | select | front/rear, desktop/ceiling |
| Power saving timeout | select | Off to 120 min |
| Brightness / Contrast | number | 0-100 |
| Volume | number | 0-20 |
| Status | sensor | Lamp ON, Standby, Warm up, Cooling, Power Saving |
| Lamp hours | sensor | total lamp runtime |
| Error status | sensor | diagnostic |
| Firmware version | sensor | diagnostic, disabled by default |
| Auto adjust | button | trigger source auto-adjustment |

You can add as many projectors as you like, one config entry per unit. The
integration polls each projector every 60 seconds, and about every 10 seconds
while the lamp is warming up or cooling down. A command's reply is the new
state, so the entities update without an extra page fetch.

### Faster control on the 7609WU

On a 7609WU, power, source, blank screen, brightness, contrast, volume, aspect
ratio, and ECO mode are sent over SNMP. Power, source, blank screen, and volume
are checked every 10 seconds, so changes made with the remote show up sooner.
Everything else still uses the web page and is read every 60 seconds.

There is nothing to configure. Home Assistant needs to reach the projector on
UDP port 161. If SNMP does not answer, or its write community is not the default
`private`, commands go through the web page as before. Other models always use
the web page.

Picture, source, and audio controls are unavailable while the projector is in
standby, warming up, or cooling. Power saving still reports those controls,
because the lamp is on. ECO mode, projection mode, and the power-saving
timeout are hidden when the firmware has not selected a value (that is normal
in standby). If several polls in a row fail, the device goes unavailable
instead of sitting on a stale snapshot.

If the projector has an admin password set, enter it during setup. The
username is hardcoded to `administrator` in the firmware so you only need the
password. If the password changes later, Home Assistant will prompt you to
reauthenticate.

Projectors can also show up automatically via DHCP discovery (the integration
watches for Dell MAC addresses and probes the web interface to confirm it's
actually a projector), but adding one manually by IP always works.

## Installation

### HACS (custom repository)

1. In HACS, open the menu and pick "Custom repositories".
2. Add `https://github.com/CaelanBorowiec/ha-dell-projector-network-control`
   with category "Integration".
3. Install "Dell Projector Network Interface" and restart Home Assistant.

### Manual

Copy `custom_components/dell_projector/` into your Home Assistant
`config/custom_components/` directory and restart.

## Upgrading from v1.x

Version 2.0.0 renames the integration domain from `dell_7609wu` to
`dell_projector`. This is a breaking change:

1. Remove the old integration (Settings → Devices & Services → delete each
   projector entry).
2. Delete `custom_components/dell_7609wu/` from your Home Assistant config.
3. Install or copy `custom_components/dell_projector/` and restart.
4. Re-add your projectors (DHCP discovery still works).
5. Update automations and scripts: entity IDs change from
   `*.dell_7609wu_*` to `*.dell_projector_*`.

## Setup

1. Go to Settings > Devices & Services > Add Integration and search for
   "Dell Projector Network Interface".
2. Enter the projector's IP address.
3. Enter the admin password if one is set on the projector, otherwise leave it
   blank.

Repeat for each projector.

## What's in this repo

| Path | Purpose |
|---|---|
| `custom_components/dell_projector/` | the Home Assistant integration |
| `docs/PROTOCOL.md` | HTTP and SNMP reference (7609WU reference device) |
| `tools/api-tester.html` | standalone test page. Open it in a browser, point it at a projector, and fire raw commands |
| `tools/smoke_test.py` | CLI test of the API client (`python tools/smoke_test.py <ip> [--password X] [--command]`). Other options change settings and cycle the lamp |
| `tools/snmp_probe.py` | read-only SNMP check and timing |

## Notes and limitations

These projectors' web server is HTTP/1.0 from 2008. There's one session cookie
(`ATOP`), state is scraped from HTML, and commands are full form posts. The
integration replays exactly what a browser would send, so read the protocol
doc before changing any of the payload handling.

Power state comes from the firmware's own status text. After turning the
projector off it reports "Cooling" for a couple of minutes before "Standby".
Turning it on usually reaches "Lamp ON" within a few seconds; "Power Saving"
is a lit state of its own, not standby. Watch the Status sensor for the
firmware's wording.

The projector password is limited to 4 characters by the firmware and the
login uses unsalted MD5. Treat it as a convenience lock, not real security.
It does not protect SNMP: anyone on the network can control a 7609WU that still
has the default write community. You can change it on the projector's Password
Setting page, but the integration then sends commands through the web page.

Getting into the HACS default store also requires a repo description and
topics on GitHub. Brand icons ship inline in
`custom_components/dell_projector/brand/` (required for HACS validation since
Home Assistant 2026.3). Until then, install it as a custom repository as
described above.

## Development

```bash
python -m venv .venv
.venv/Scripts/pip install aiohttp ruff          # Windows
ruff check custom_components tools
python tools/smoke_test.py <projector-ip> --command
```

CI runs [HACS validation](https://github.com/hacs/action),
[hassfest](https://github.com/home-assistant/actions) and ruff on every push.
