"""Command-line interface: ``iluxpy --help``."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import sys
from collections.abc import Awaitable, Callable
from dataclasses import asdict, is_dataclass
from enum import Enum
from typing import Any

from . import protocol as p
from .const import ADDRESS_BROADCAST, DEFAULT_MESH_NAME, EFFECT_NAMES, DataType, Effect
from .credentials import derive_password, generate_mesh_credentials
from .discovery import discover, find_mesh_device
from .exceptions import IluxError
from .mesh import IluxMesh
from .models import Light
from .protocol import group_address


def _address(value: str) -> int:
    try:
        address = int(value, 0)
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"not a number: {value!r} (use 129 or 0x81)") from err
    if not 0 <= address <= 0xFFFF:
        raise argparse.ArgumentTypeError("address must be 0-0xFFFF")
    return address


def _rgb(value: str) -> tuple[int, int, int]:
    raw = value.lstrip("#")
    if len(raw) != 6:
        raise argparse.ArgumentTypeError("color must be RRGGBB")
    try:
        return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError as err:
        raise argparse.ArgumentTypeError("color must be RRGGBB hex") from err


def _effect(value: str) -> int | str:
    if value == "stop":
        return value
    with contextlib.suppress(ValueError):
        return int(value, 0)
    key = value.upper().replace("-", "_")
    if key in Effect.__members__:
        return Effect[key]
    names = ", ".join(e.name.lower().replace("_", "-") for e in Effect)
    raise argparse.ArgumentTypeError(f"unknown effect {value!r}; use a number or one of: {names}")


def _json_default(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, bytes):
        return value.hex()
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise TypeError(type(value).__name__)


def _print_json(value: Any) -> None:
    print(json.dumps(value, default=_json_default, indent=2))


def _target(args: argparse.Namespace) -> int:
    if args.group is not None:
        return group_address(args.group)
    return int(args.to) if args.to is not None else ADDRESS_BROADCAST


def _require_target(args: argparse.Namespace) -> int:
    if args.to is None:
        raise SystemExit(f"{args.command}: --to ADDRESS is required")
    return int(args.to)


def _describe(light: Light) -> str:
    s = light.state
    parts = [f"0x{light.address:02X}", "online" if s.online else "offline"]
    if s.is_on is not None:
        parts.append("on" if s.is_on else "off")
    if s.brightness is not None:
        parts.append(f"brightness={s.brightness}")
    if s.data_type is not None:
        mode = s.data_type.name.lower() if isinstance(s.data_type, Enum) else str(s.data_type)
        parts.append(f"mode={mode}")
    if s.hs_color is not None and s.data_type == DataType.COLOR:
        hue, sat = s.hs_color
        parts.append(f"hs=({hue:.0f},{sat:.0f}%)")
    if s.color_temp is not None and s.data_type == DataType.CCT:
        parts.append(f"ct={s.color_temp}")
    if s.effect is not None and s.data_type == DataType.DYNAMIC:
        name = EFFECT_NAMES.get(s.effect, str(s.effect)) if isinstance(s.effect, Effect) else str(s.effect)
        parts.append(f"effect={name!r}")
    if light.name:
        parts.append(f"name={light.name!r}")
    if light.details is not None:
        d = light.details
        kind = d.device_type.name.lower() if isinstance(d.device_type, Enum) else str(d.device_type)
        parts.append(f"type={kind} fw={d.firmware_version} mac={d.mac}")
    return "  ".join(parts)


# --- Commands that do not connect -----------------------------------------------------------------


async def cmd_scan(args: argparse.Namespace) -> None:
    results = await discover(args.timeout, args.mesh)
    if args.json:
        _print_json([{"ble_address": d.address, **asdict(a)} for d, a in results])
        return
    if not results:
        print("No iLUX Mesh lamps found.")
        return
    print(f"{'BLE address':<20} {'RSSI':>5}  {'mesh':<17} {'addr':>5}  password")
    for device, adv in results:
        password = adv.derived_password or "?"
        note = "  (new/reset lamp)" if adv.is_unprovisioned else ""
        mesh_addr = f"0x{adv.mesh_address:02X}" if adv.mesh_address is not None else "?"
        print(f"{device.address:<20} {adv.rssi or '':>5}  {adv.mesh_name or '?':<17} {mesh_addr:>5}  {password}{note}")


def cmd_password(args: argparse.Namespace) -> None:
    password = derive_password(args.name)
    if password is None:
        raise SystemExit(f"{args.name!r} is not an app-generated mesh name; the password cannot be derived")
    print(password)


def cmd_new_mesh(args: argparse.Namespace) -> None:
    name, password = generate_mesh_credentials()
    print(f"name: {name}\npassword: {password}")


# --- Commands that connect ------------------------------------------------------------------------


async def _connect(args: argparse.Namespace) -> IluxMesh:
    mesh_name = args.mesh or DEFAULT_MESH_NAME
    found = await find_mesh_device(mesh_name, args.timeout, args.device)
    if found is None:
        where = f" at {args.device}" if args.device else ""
        raise SystemExit(f"No lamp in mesh {mesh_name!r}{where} found (scan with `iluxpy scan`).")
    device, adv = found
    logging.getLogger(__name__).info("connecting through %s (RSSI %s)", device.address, adv.rssi)
    mesh = IluxMesh(device, mesh_name, args.password, mac=args.mac, advertisement=adv)
    await mesh.connect()
    return mesh


async def cmd_status(mesh: IluxMesh, args: argparse.Namespace) -> None:
    await mesh.refresh()
    lights = await mesh.wait_for_lights(timeout=args.wait)
    if args.names:
        for address in lights:
            with contextlib.suppress(IluxError):
                await mesh.get_name(address, timeout=2.0)
        lights = mesh.lights
    if args.json:
        _print_json([asdict(light) for light in sorted(lights.values(), key=lambda li: li.address)])
        return
    if not lights:
        print("No status reports received.")
    for light in sorted(lights.values(), key=lambda li: li.address):
        print(_describe(light))


async def cmd_monitor(mesh: IluxMesh, args: argparse.Namespace) -> None:
    def on_event(event: p.Event) -> None:
        if args.json:
            print(
                json.dumps({"event": type(event).__name__, **asdict(event)}, default=_json_default),
                flush=True,
            )
        else:
            print(event, flush=True)

    lost = asyncio.Event()
    mesh.register_callback(on_event)
    mesh.register_connection_callback(lambda connected: None if connected else lost.set())
    await mesh.refresh()
    print("Listening; press Ctrl-C to stop.", file=sys.stderr)
    await lost.wait()
    print("Connection lost.", file=sys.stderr)


async def cmd_on(mesh: IluxMesh, args: argparse.Namespace) -> None:
    await mesh.turn_on(_target(args), brightness=args.brightness, rgb=args.rgb, hs=args.hs, color_temp=args.ct)


async def cmd_off(mesh: IluxMesh, args: argparse.Namespace) -> None:
    await mesh.turn_off(_target(args), delay=args.delay)


async def cmd_brightness(mesh: IluxMesh, args: argparse.Namespace) -> None:
    await mesh.set_brightness(args.level, _target(args))


async def cmd_color(mesh: IluxMesh, args: argparse.Namespace) -> None:
    if args.hs is not None:
        hue, saturation = args.hs
        await mesh.set_hs(hue, saturation, _target(args))
    elif args.rgb is not None:
        red, green, blue = args.rgb
        await mesh.set_rgb(red, green, blue, _target(args))
    else:
        raise SystemExit("color: give RRGGBB or --hs HUE SAT")


async def cmd_ct(mesh: IluxMesh, args: argparse.Namespace) -> None:
    await mesh.set_color_temp(args.value, _target(args))


async def cmd_effect(mesh: IluxMesh, args: argparse.Namespace) -> None:
    if args.effect == "stop":
        await mesh.stop_effect(_target(args))
    else:
        await mesh.set_effect(args.effect, _target(args), speed=args.speed, fade=args.fade)


async def cmd_scene(mesh: IluxMesh, args: argparse.Namespace) -> None:
    if args.action == "call":
        await mesh.call_scene(args.scene, _target(args))
    elif args.action == "delete":
        await mesh.delete_scene(args.scene, _target(args))
    else:
        await mesh.refresh()
        await mesh.wait_for_lights(timeout=args.wait)
        addresses = None if args.to is None else [int(args.to)]
        await mesh.store_scene(args.scene, addresses)


async def cmd_group(mesh: IluxMesh, args: argparse.Namespace) -> None:
    address = _require_target(args)
    if args.action == "add":
        await mesh.add_to_group(args.number, address)
    elif args.action == "remove":
        await mesh.remove_from_group(args.number, address)
    else:
        print(", ".join(str(g) for g in await mesh.get_groups(address)) or "(none)")


async def cmd_name(mesh: IluxMesh, args: argparse.Namespace) -> None:
    address = _require_target(args)
    if args.new_name is None:
        print(await mesh.get_name(address))
    else:
        await mesh.set_name(args.new_name, address)


async def cmd_time(mesh: IluxMesh, args: argparse.Namespace) -> None:
    if args.action == "sync":
        await mesh.sync_time(_target(args))
    else:
        print((await mesh.get_time(_require_target(args))).to_datetime().isoformat())


async def cmd_memory(mesh: IluxMesh, args: argparse.Namespace) -> None:
    if args.state is None:
        print("on" if await mesh.get_power_on_memory(_require_target(args)) else "off")
    else:
        await mesh.set_power_on_memory(args.state == "on", _target(args))


async def cmd_reset(mesh: IluxMesh, args: argparse.Namespace) -> None:
    address = _require_target(args)
    if not args.yes:
        raise SystemExit(f"This removes lamp 0x{address:02X} from mesh {mesh.mesh_name!r}. Re-run with --yes.")
    await mesh.reset(address)


async def cmd_provision(mesh: IluxMesh, args: argparse.Namespace) -> None:
    from .provision import provision

    results = await provision(mesh, args.name, args.new_password, used_addresses=args.used or (), scan_time=args.wait)
    if not results:
        print("No new lamps found.")
    for lamp in results:
        print(f"{lamp.details.mac}: 0x{lamp.old_address:02X} -> 0x{lamp.new_address:02X} in mesh {args.name!r}")


async def cmd_raw(mesh: IluxMesh, args: argparse.Namespace) -> None:
    command = p.Command(int(args.opcode, 0), bytes.fromhex(args.params))
    if args.listen:
        events = await mesh.collect(command, lambda e: True, args.listen, _target(args))
        for event in events:
            print(event)
    else:
        await mesh.send(command, _target(args))


# --- Argument parsing -----------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="iluxpy", description="Control iLUX Mesh lights over Bluetooth.")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="-v for info, -vv for packet logs")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    conn = argparse.ArgumentParser(add_help=False)
    group = conn.add_argument_group("connection")
    group.add_argument("-m", "--mesh", help=f"mesh name (default {DEFAULT_MESH_NAME!r}; see `scan`)")
    group.add_argument("-p", "--password", help="mesh password (derived from the name when possible)")
    group.add_argument("-d", "--device", help="Bluetooth address of the lamp to connect through")
    group.add_argument("--mac", help="lamp MAC address, if the Bluetooth address is not one (macOS)")
    group.add_argument("-t", "--timeout", type=float, default=10.0, help="scan timeout in seconds")
    group.add_argument("--json", action="store_true", help="JSON output where supported")

    target = argparse.ArgumentParser(add_help=False)
    tgroup = target.add_argument_group("target (default: every lamp)").add_mutually_exclusive_group()
    tgroup.add_argument("--to", type=_address, metavar="ADDRESS", help="one lamp's mesh address, e.g. 0x81")
    tgroup.add_argument("--group", type=int, metavar="N", help="group number")

    s = sub.add_parser("scan", help="list nearby lamps and their meshes")
    s.add_argument("-m", "--mesh", help="only this mesh")
    s.add_argument("-t", "--timeout", type=float, default=10.0)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_scan, connect=False)

    s = sub.add_parser("password", help="print the password of an app-created mesh name")
    s.add_argument("name")
    s.set_defaults(func=cmd_password, connect=False)

    s = sub.add_parser("new-mesh", help="make up a mesh name and password like the app does")
    s.set_defaults(func=cmd_new_mesh, connect=False)

    s = sub.add_parser("status", parents=[conn], help="show every lamp's state")
    s.add_argument("--wait", type=float, default=3.0, help="seconds to collect reports")
    s.add_argument("--names", action="store_true", help="also ask each lamp for its name")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("monitor", parents=[conn], help="print notifications as they arrive")
    s.set_defaults(func=cmd_monitor)

    s = sub.add_parser("on", parents=[conn, target], help="turn on")
    s.add_argument("-b", "--brightness", type=int, metavar="0-255")
    cgroup = s.add_mutually_exclusive_group()
    cgroup.add_argument("--rgb", type=_rgb, metavar="RRGGBB")
    cgroup.add_argument("--hs", type=float, nargs=2, metavar=("HUE", "SAT"))
    cgroup.add_argument("--ct", type=int, metavar="0-100", help="color temperature")
    s.set_defaults(func=cmd_on)

    s = sub.add_parser("off", parents=[conn, target], help="turn off")
    s.add_argument("--delay", type=int, metavar="SECONDS")
    s.set_defaults(func=cmd_off)

    s = sub.add_parser("brightness", parents=[conn, target], help="set brightness")
    s.add_argument("level", type=int, metavar="0-255")
    s.set_defaults(func=cmd_brightness)

    s = sub.add_parser("color", parents=[conn, target], help="set color")
    s.add_argument("rgb", type=_rgb, nargs="?", metavar="RRGGBB")
    s.add_argument("--hs", type=float, nargs=2, metavar=("HUE", "SAT"), help="hue 0-360, saturation 0-100")
    s.set_defaults(func=cmd_color)

    s = sub.add_parser("ct", parents=[conn, target], help="set color temperature")
    s.add_argument("value", type=int, metavar="0-100")
    s.set_defaults(func=cmd_ct)

    s = sub.add_parser("effect", parents=[conn, target], help="start a built-in effect, or `effect stop`")
    s.add_argument("effect", type=_effect, help="number or name (seven-colors, random-colors, ...) or 'stop'")
    s.add_argument("--speed", type=float, metavar="0-100", help="like the app's slider (default 50)")
    s.add_argument("--fade", type=int, default=0, metavar="BYTE", help="transition byte (app: 0 or 255)")
    s.set_defaults(func=cmd_effect)

    s = sub.add_parser("scene", parents=[conn, target], help="call, store or delete a scene")
    s.add_argument("action", choices=["call", "store", "delete"])
    s.add_argument("scene", type=int, metavar="ID")
    s.add_argument("--wait", type=float, default=3.0, help="store: seconds to collect current state")
    s.set_defaults(func=cmd_scene)

    s = sub.add_parser("group", parents=[conn, target], help="manage a lamp's groups (needs --to)")
    s.add_argument("action", choices=["add", "remove", "list"])
    s.add_argument("number", type=int, nargs="?", default=0, metavar="N")
    s.set_defaults(func=cmd_group)

    s = sub.add_parser("name", parents=[conn, target], help="show or set a lamp's name (needs --to)")
    s.add_argument("new_name", nargs="?")
    s.set_defaults(func=cmd_name)

    s = sub.add_parser("time", parents=[conn, target], help="sync or show the lamps' clock")
    s.add_argument("action", choices=["sync", "show"])
    s.set_defaults(func=cmd_time)

    s = sub.add_parser("memory", parents=[conn, target], help="show or set power-on state memory")
    s.add_argument("state", nargs="?", choices=["on", "off"])
    s.set_defaults(func=cmd_memory)

    s = sub.add_parser("reset", parents=[conn, target], help="remove a lamp from the mesh (needs --to)")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_reset)

    s = sub.add_parser(
        "provision", parents=[conn], help="EXPERIMENTAL: move new lamps from the default mesh into a mesh"
    )
    s.add_argument("--name", required=True, help="target mesh name (see `new-mesh`)")
    s.add_argument("--new-password", help="target mesh password (derived from the name when possible)")
    s.add_argument("--used", type=_address, nargs="*", metavar="ADDR", help="addresses already used there")
    s.add_argument("--wait", type=float, default=5.0, help="seconds to collect new lamps")
    s.set_defaults(func=cmd_provision)

    s = sub.add_parser("raw", parents=[conn, target], help="send a raw command")
    s.add_argument("opcode", help="e.g. 0xF3")
    s.add_argument("params", nargs="?", default="", help="parameter bytes as hex")
    s.add_argument("--listen", type=float, metavar="SECONDS", help="print notifications for this long")
    s.set_defaults(func=cmd_raw)
    return parser


async def _run(args: argparse.Namespace) -> None:
    func: Callable[..., Any] = args.func
    if not getattr(args, "connect", True):
        result = func(args)
        if asyncio.iscoroutine(result):
            await result
        return
    if args.command == "provision":
        args.mesh = args.mesh or DEFAULT_MESH_NAME
        if args.new_password is None:
            args.new_password = derive_password(args.name)
            if args.new_password is None:
                raise SystemExit("provision: --new-password is required for this mesh name")
    mesh = await _connect(args)
    try:
        coro: Awaitable[None] = func(mesh, args)
        await coro
        await asyncio.sleep(0.3)  # let the last write reach the mesh before disconnecting
    finally:
        await mesh.disconnect()


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    level = logging.WARNING - 10 * min(args.verbose, 2)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.verbose < 2:
        logging.getLogger("bleak").setLevel(logging.WARNING)
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass
    except IluxError as err:
        raise SystemExit(f"error: {err}") from None


if __name__ == "__main__":
    main()
