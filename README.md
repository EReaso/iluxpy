# iluxpy

Local Bluetooth control of **iLUX Mesh** lights (Lighting EVER / LE / Lepro floodlights, strips
and bulbs that use the *iLUX Mesh* app). No cloud, no account, no gateway.

* Async Python library built on [bleak](https://github.com/hbldh/bleak), ready for Home Assistant
  (uses `bleak-retry-connector`, works with ESPHome Bluetooth proxies).
* Logs in to your mesh **without asking for a password**: app-created meshes have a password
  derived from their name, which the lamps advertise.
* On/off, brightness, RGB / hue-saturation, color temperature, built-in effects, groups, scenes,
  names, clock, power-on memory, and (experimental) adding new lamps.
* A command-line tool, `iluxpy`.
* A protocol write-up in [docs/PROTOCOL.md](docs/PROTOCOL.md).

> **Status: alpha.** The protocol was reverse-engineered from the Android app, and the crypto is
> verified against the app's own code. It has not yet been run against real lamps; please report
> what works and what doesn't.

## Install

```sh
pip install iluxpy        # or: uv add iluxpy
```

From a checkout: `uv sync`, then `uv run iluxpy --help`.

Requires Python 3.11+ and a Bluetooth LE adapter (Linux/BlueZ, macOS or Windows).

## Command line

```sh
iluxpy scan                       # find lamps, their mesh name and password
iluxpy status -m 191430           # state of every lamp in mesh "191430"
iluxpy on -m 191430               # everything on
iluxpy on -m 191430 --to 0x81 -b 128 --rgb ff6000
iluxpy color -m 191430 --hs 240 100
iluxpy ct -m 191430 --to 0x82 30
iluxpy effect -m 191430 seven-colors --speed 80
iluxpy effect -m 191430 stop
iluxpy off -m 191430 --group 1
iluxpy scene -m 191430 call 3
iluxpy monitor -m 191430 -vv      # print every notification, with packet logs
```

`--to` targets one lamp by mesh address, `--group` targets a group. With neither, the command goes
to every lamp. `-p` sets the password for meshes whose password can't be derived; `-d` picks which
lamp to connect through. Run `iluxpy COMMAND --help` for details.

## Library

```python
import asyncio
from iluxpy import IluxMesh, find_mesh_device


async def main() -> None:
    found = await find_mesh_device("191430")
    if found is None:
        raise SystemExit("no lamp from mesh 191430 in range")
    device, advert = found
    async with IluxMesh(device, "191430", advertisement=advert) as mesh:
        lights = await mesh.wait_for_lights()
        for address, light in lights.items():
            print(hex(address), light.state)

        await mesh.turn_on(brightness=200)  # all lamps
        await mesh.turn_on(0x81, rgb=(255, 96, 0))  # one lamp
        await mesh.set_color_temp(30, address=0x82)
        details = await mesh.get_details(0x81)  # type, firmware, MAC
        print(details.device_type, details.supports_color)


asyncio.run(main())
```

* `IluxMesh(ble_device, mesh_name, mesh_password=None)`: the password is derived when possible.
* State arrives as notifications. `mesh.lights` holds the latest `Light` per address.
  Subscribe with `register_light_callback(cb, address=None)`, `register_callback(cb)` (raw events)
  and `register_connection_callback(cb)`.
* Control: `turn_on`, `turn_off`, `set_brightness`, `set_rgb`, `set_hs`, `set_color_temp`,
  `set_effect`, `stop_effect`, `call_scene`, `store_scene`, `add_to_group`, `set_name`,
  `sync_time`, `set_power_on_memory`, `reset`. Use `send(command, address)` with builders from
  `iluxpy.protocol` for anything else.
* Queries: `get_details`, `get_name`, `get_groups`, `get_scenes`, `get_time`,
  `get_power_on_memory`, `refresh`.
* Units: brightness 0-255, color temperature 0-100 (as in the app), hue in degrees, saturation in
  percent.

### Home Assistant

Pass the `BLEDevice` from `homeassistant.components.bluetooth`. Use `parse_advertisement()` in
discovery, and `mesh.set_ble_device()` when HA gives you a newer one. One connection serves the
whole mesh, so an integration should keep a single `IluxMesh` per mesh and create one light entity
per address from `mesh.lights`.

### Testing without lamps

`iluxpy.simulator.SimulatedMesh` is an in-memory mesh that checks logins and decrypts commands:

```python
from iluxpy.simulator import SimulatedLamp, SimulatedMesh

sim = SimulatedMesh("191430", "3053", [SimulatedLamp(0x81)])
mesh = IluxMesh(sim.ble_device, "191430", client_factory=sim.client_factory)
```

## Meshes and passwords

The app names each mesh `DDHHMM` (day, hour + 1, minute when it was created) and derives a
4-digit password from those digits. `iluxpy scan` shows the derived password; `iluxpy password
191430` computes one. New or reset lamps are in the default mesh `LEMesh` / `5188`.

**Adding lamps (experimental):** reset the new lamps so they advertise `LEMesh`, then run
`iluxpy provision --name 191430 --used 0x81 0x82`. Pass your mesh name and the addresses
already in use. `iluxpy new-mesh` makes up a fresh name and password the way the app does.

## Known gaps

* Not yet tested on hardware (see *Status* above).
* Color temperature is passed through as the app's 0-100 scale; which end is warm still needs
  checking on a real lamp.
* On macOS, Bluetooth addresses are UUIDs. The MAC needed for encryption is taken from the
  advertisement; pass `mac=` if that doesn't work.
* Alarms/timers, music mode, strip-specific modes and the cloud gateway are only partly covered
  (raw builders exist for some).

## Development

```sh
uv sync
uv run pytest
uv run ruff check . && uv run mypy
```

The crypto tests use vectors produced by the app itself:

* `tests/data/native_vectors.json`: from the app's `libTelinkCrypto.so`, run under emulation
  with `tools/gen_native_vectors.py`.
* `tests/data/app_vectors.json`: outputs recorded from the app's Java login and color
  routines. The harness that produced them is not distributed because it reproduces app code.

## AI usage

This project was written with substantial help from AI coding tools (Claude), including the
protocol reverse-engineering, library code, tests and documentation. Changes are reviewed by a
human, but treat it with the same caution as any alpha-quality code.

## Disclaimer

Not affiliated with Lighting EVER, LEPRO or Telink. Written for interoperability with lamps you
own.
