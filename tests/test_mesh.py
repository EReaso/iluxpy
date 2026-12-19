from __future__ import annotations

import asyncio

import pytest
from bleak.backends.device import BLEDevice

from iluxpy import IluxMesh, group_address
from iluxpy import protocol as p
from iluxpy.const import ADDRESS_BROADCAST, DataType, DeviceType, Effect, Opcode
from iluxpy.discovery import IluxAdvertisement
from iluxpy.exceptions import (
    AuthenticationError,
    InvalidCredentialsError,
    NotConnectedError,
    ResponseTimeoutError,
)
from iluxpy.mesh import effect_speed_to_switch_time, switch_time_to_effect_speed
from iluxpy.provision import allocate_addresses, provision
from iluxpy.simulator import SimulatedLamp, SimulatedMesh


def make_sim(**kwargs: object) -> SimulatedMesh:
    lamps = [
        SimulatedLamp(0x81, mac="A4:C1:38:00:00:81", name="Desk", is_on=True, brightness=100),
        SimulatedLamp(0x82, mac="A4:C1:38:00:00:82", device_type=DeviceType.LIGHT_CCT, data_type=DataType.CCT),
    ]
    return SimulatedMesh("191430", "3053", lamps, **kwargs)  # type: ignore[arg-type]


async def connected(sim: SimulatedMesh, password: str | None = None) -> IluxMesh:
    mesh = IluxMesh(sim.ble_device, sim.mesh_name, password, client_factory=sim.client_factory)
    await mesh.connect()
    return mesh


async def test_login_and_initial_status() -> None:
    sim = make_sim()
    mesh = await connected(sim)  # password derived from the app-style name
    assert mesh.connected
    lights = await mesh.wait_for_lights(count=2, timeout=1)
    assert set(lights) == {0x81, 0x82}
    assert lights[0x81].state.is_on and lights[0x81].state.brightness == 100
    assert lights[0x82].state.data_type == DataType.CCT
    await mesh.disconnect()
    assert not mesh.connected


async def test_wrong_password_raises() -> None:
    sim = make_sim()
    mesh = IluxMesh(sim.ble_device, "191430", "0000", client_factory=sim.client_factory)
    with pytest.raises(AuthenticationError):
        await mesh.connect()
    assert not mesh.connected
    assert sim.client is not None and not sim.client.is_connected


def test_password_required_for_custom_names() -> None:
    with pytest.raises(InvalidCredentialsError):
        IluxMesh(BLEDevice("A4:C1:38:00:00:01", None, None), "Living room")


def test_mac_needed_on_macos() -> None:
    device = BLEDevice("5D6E4F2A-0000-0000-0000-000000000000", None, None)
    with pytest.raises(ValueError):
        IluxMesh(device, "LEMesh")
    IluxMesh(device, "LEMesh", mac="A4:C1:38:00:00:01")
    adv = IluxAdvertisement(device.address, "LEMesh", 0x81, 0, 0, 0, bytes.fromhex("01000038"), -50)
    IluxMesh(device, "LEMesh", advertisement=adv)


async def test_send_requires_connection() -> None:
    sim = make_sim()
    mesh = IluxMesh(sim.ble_device, sim.mesh_name, client_factory=sim.client_factory)
    with pytest.raises(NotConnectedError):
        await mesh.turn_on()


async def test_light_control_round_trip() -> None:
    sim = make_sim()
    mesh = await connected(sim)
    desk, ceiling = sim.lamps

    await mesh.turn_off()
    assert not desk.is_on and not ceiling.is_on
    await mesh.turn_on(0x81, brightness=42)
    assert desk.is_on and desk.brightness == 42 and not ceiling.is_on
    await mesh.turn_on(0x81, rgb=(0, 0, 255))
    assert (desk.hue, desk.saturation, desk.data_type) == (170, 255, DataType.COLOR)
    await mesh.turn_on(0x81, hs=(0, 100), brightness=7)
    assert (desk.hue, desk.saturation, desk.brightness) == (0, 255, 7)
    await mesh.turn_on(0x82, color_temp=80, brightness=9)
    assert (ceiling.color_temp, ceiling.brightness, ceiling.is_on) == (80, 9, True)
    await mesh.set_effect(Effect.SEVEN_COLORS, 0x81, speed=100)
    assert desk.data_type == DataType.DYNAMIC and desk.effect_switch_time == 81
    await asyncio.sleep(0)

    state = mesh.lights[0x81].state
    assert state.effect_active and state.effect == Effect.SEVEN_COLORS
    assert mesh.lights[0x82].state.color_temp == 80

    destinations = {dst for dst, _, _ in sim.commands}
    assert destinations == {ADDRESS_BROADCAST, 0x81, 0x82}


async def test_turn_on_argument_checks() -> None:
    mesh = await connected(make_sim())
    with pytest.raises(ValueError):
        await mesh.turn_on(rgb=(1, 2, 3), color_temp=10)
    with pytest.raises(ValueError):
        await mesh.set_effect(Effect.SINGLE_COLOR, speed=10, switch_time=100)
    with pytest.raises(ValueError):
        await mesh.reset(ADDRESS_BROADCAST)


async def test_queries() -> None:
    sim = make_sim()
    mesh = await connected(sim)
    details = await mesh.get_details(0x81)
    assert details.mac == "A4:C1:38:00:00:81" and details.device_type == DeviceType.LIGHT_RGBWC
    assert await mesh.get_name(0x81) == "Desk"
    await mesh.set_name("Lamp", 0x82)
    assert await mesh.get_name(0x82) == "Lamp"
    assert await mesh.get_power_on_memory(0x81) is True
    await mesh.set_power_on_memory(False, 0x81)
    assert await mesh.get_power_on_memory(0x81) is False
    light = mesh.get_light(0x81)
    assert light is not None and light.details == details and light.power_on_memory is False


async def test_groups_and_group_addressing() -> None:
    sim = make_sim()
    mesh = await connected(sim)
    await mesh.add_to_group(1, 0x82)
    assert await mesh.get_groups(0x82) == (1,)
    await mesh.turn_off(group_address(1))
    assert sim.lamps[0].is_on and not sim.lamps[1].is_on
    await mesh.remove_from_group(1, 0x82)
    assert await mesh.get_groups(0x82) == ()


async def test_scenes() -> None:
    sim = make_sim()
    mesh = await connected(sim)
    await mesh.turn_on(0x81, rgb=(255, 0, 0), brightness=50)
    await mesh.wait_for_lights(count=2, timeout=0.2)
    await mesh.store_scene(3)
    assert await mesh.get_scenes(0x81) == (3,)
    await mesh.turn_off()
    await mesh.call_scene(3)
    assert sim.lamps[0].is_on and sim.lamps[0].brightness == 50 and sim.lamps[0].hue == 0
    await mesh.delete_scene(3)
    assert await mesh.get_scenes(0x81) == ()


async def test_time() -> None:
    from datetime import datetime

    sim = make_sim()
    mesh = await connected(sim)
    await mesh.sync_time(when=datetime(2026, 12, 19, 13, 30, 5))
    assert (await mesh.get_time(0x82)).to_datetime() == datetime(2026, 12, 19, 13, 30, 5)


async def test_request_timeout() -> None:
    sim = make_sim()
    mesh = await connected(sim)
    with pytest.raises(ResponseTimeoutError):
        await mesh.get_name(0x99, timeout=0.05)


async def test_callbacks_and_disconnect() -> None:
    sim = make_sim()
    mesh = IluxMesh(sim.ble_device, sim.mesh_name, client_factory=sim.client_factory)
    events: list[p.Event] = []
    updates: list[int] = []
    connection: list[bool] = []
    mesh.register_callback(events.append)
    unsubscribe = mesh.register_light_callback(lambda light: updates.append(light.address), 0x81)
    mesh.register_connection_callback(connection.append)
    await mesh.connect()
    assert any(isinstance(e, p.StatusReport) for e in events)
    assert updates == [0x81]
    unsubscribe()
    await mesh.turn_on(0x81)
    assert updates == [0x81]

    waiter = asyncio.create_task(mesh.get_name(0x99, timeout=5))
    await asyncio.sleep(0)
    assert sim.client is not None
    sim.client.drop_connection()
    with pytest.raises(NotConnectedError):
        await waiter
    assert connection == [True, False] and not mesh.connected

    await mesh.connect()  # reconnects with a fresh session key
    await mesh.turn_off(0x81)
    assert not sim.lamps[0].is_on


async def test_corrupt_notifications_are_ignored() -> None:
    sim = make_sim()
    mesh = await connected(sim)
    events: list[p.Event] = []
    mesh.register_callback(events.append)
    assert sim.client is not None and sim.client._notify is not None
    sim.client._notify(None, bytearray(20))
    sim.client._notify(None, bytearray(3))
    assert events == []


def test_effect_speed_mapping() -> None:
    assert effect_speed_to_switch_time(0) == 10000
    assert effect_speed_to_switch_time(100) == 81
    assert effect_speed_to_switch_time(50) == 1785
    for speed in (0, 25, 50, 75, 100):
        assert abs(switch_time_to_effect_speed(effect_speed_to_switch_time(speed)) - speed) <= 1
    with pytest.raises(ValueError):
        effect_speed_to_switch_time(101)


def test_allocate_addresses() -> None:
    assert allocate_addresses(3, {0x80, 0x82}) == [0x81, 0x83, 0x84]
    assert allocate_addresses(1, range(0x80, 0x100)) == [0x01]


async def test_provision_moves_new_lamps() -> None:
    # Two factory-fresh lamps sharing the same address, plus one in the target mesh already at 0x80.
    lamps = [
        SimulatedLamp(0x01, mac="A4:C1:38:00:00:0A"),
        SimulatedLamp(0x01, mac="A4:C1:38:00:00:0B"),
    ]
    sim = SimulatedMesh("LEMesh", "5188", lamps)
    mesh = await connected(sim)
    results = await provision(mesh, "191430", "3053", used_addresses={0x80}, scan_time=0.05)
    assert sorted(r.new_address for r in results) == [0x81, 0x82]
    assert sorted(lamp.address for lamp in lamps) == [0x81, 0x82]
    assert all(lamp.mesh_credentials == "1914303053" for lamp in lamps)
    assert any(opcode == Opcode.DEVICE_ADDRESS_SET for _, opcode, _ in sim.commands)


async def test_provision_needs_default_mesh() -> None:
    mesh = await connected(make_sim())
    with pytest.raises(Exception, match="default mesh"):
        await provision(mesh, "191430", "3053")
