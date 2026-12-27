from __future__ import annotations

import pytest

from iluxpy import protocol as p
from iluxpy.const import DataType, DeviceType, Effect, Opcode, SecondaryType
from iluxpy.exceptions import InvalidCredentialsError
from iluxpy.models import DeviceDetails, LightState, MeshTime


def raw(cmd: p.Command) -> str:
    return f"{cmd.opcode:02x}:{cmd.params.hex()}"


# Expected bytes are read off the app's MeshController methods named in each builder's docstring.
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (p.set_power(True), "f3:0101"),
        (p.set_power(False), "f3:0100"),
        (p.turn_off_after(300), "f3:01002c01"),
        (p.set_brightness(128), "f3:0280"),
        (p.set_brightness_and_power(10, True), "f3:030a01"),
        (p.set_hs(170, 255), "f3:04aaff"),
        (p.set_rgb(255, 0, 0), "f3:0400ff"),
        (p.set_rgb_and_power(255, 0, 0), "f3:0500ff01ff0000"),
        (p.set_hs_brightness_and_power(170, 255, 40, True), "f3:06aaff2801"),
        (p.set_color_temp_and_power(30, True), "f3:091e01"),
        (p.set_effect(Effect.SEVEN_COLORS, 1000, 255), "f3:0b03e803ff"),
        (p.stop_effect(), "f3:0c00"),
        (p.set_strip_effect(Effect.STRIP_METEOR, 50, 1, 2), "f3:1624320102"),
        (p.short_click(), "f3:0e"),
        (p.start_close_delay(), "f3:0f"),
        (p.set_close_delay(90), "f8:5a00"),
        (p.get_device_details(), "ea:10f1"),
        (p.get_device_details(b"\x01\x02\x03"), "ea:10f1010203"),
        (p.get_name(), "ea:10f0"),
        (p.get_power_on_memory(), "ea:10f2"),
        (p.get_device_info(), "da:10"),
        (p.find_devices(), "01:"),
        (p.set_name("Desk"), "f0:4465736b0000000000"),
        (p.set_power_on_memory(True), "f2:00"),
        (p.set_power_on_memory(False), "f2:01"),
        (p.set_time(MeshTime(2026, 12, 19, 13, 30, 5)), "d8:ea070c130d1e05"),
        (p.get_time(), "e8:10"),
        (p.set_group_membership(1, True), "d7:010180"),
        (p.set_group_membership(1, False), "d7:000180"),
        (p.get_groups(), "dd:1001"),
        (p.delete_scene(3), "ee:0003"),
        (p.call_scene(3), "ef:03"),
        (p.get_scenes(), "c0:10ff"),
        (p.set_address(0x81, bytes.fromhex("a4c138010203")), "e0:8100a4c138010203"),
        (p.set_mesh_credentials("191430", "3053"), "fe:31393134333033303533"),
        (p.kick_out(), "e3:01"),
    ],
)
def test_builders(command: p.Command, expected: str) -> None:
    assert raw(command) == expected


def test_builder_validation() -> None:
    with pytest.raises(ValueError):
        p.set_brightness(256)
    assert raw(p.set_color_temp_and_power(255, True)) == "f3:09ff01"
    with pytest.raises(ValueError):
        p.set_color_temp_and_power(256)
    with pytest.raises(ValueError):
        p.set_name("much too long")
    with pytest.raises(InvalidCredentialsError):
        p.set_mesh_credentials("my-long-mesh", "1234")
    with pytest.raises(ValueError):
        p.Command(0x100)
    with pytest.raises(ValueError):
        p.group_address(255)


def test_store_scene_per_data_type() -> None:
    color = LightState(1, is_on=True, data_type=DataType.COLOR, brightness=200, hue=10, saturation=20)
    assert p.store_scene(2, color).opcode == Opcode.SCENE_EDIT
    assert p.store_scene(2, color).params.hex() == "01020301c80a14"
    cct = LightState(1, is_on=False, data_type=DataType.CCT, brightness=5, color_temp=70)
    assert p.store_scene(2, cct).params.hex() == "010204000546"
    effect = LightState(1, data_type=DataType.DYNAMIC, effect=Effect.RANDOM_COLORS, effect_switch_time=625)
    assert p.store_scene(9, effect).params.hex() == "01090504710200"
    with pytest.raises(ValueError):
        p.store_scene(1, LightState(1))


def notification(source: int, opcode: int, params: bytes) -> p.Notification:
    plain = bytes([1, 2, 3, source, 0, 0, 0, opcode, 0x11, 0x02]) + params.ljust(10, b"\0")
    parsed = p.Notification.from_plaintext(plain)
    assert parsed is not None
    return parsed


def test_notification_rejects_other_vendors() -> None:
    assert p.Notification.from_plaintext(bytes(20)) is None
    assert p.Notification.from_plaintext(b"short") is None


def test_decode_online_status_color() -> None:
    (event,) = p.decode_notification(notification(0x80, Opcode.ONLINE_STATUS, bytes.fromhex("81010301c80a14050501")))
    assert isinstance(event, p.StatusReport)
    assert (event.address, event.online, event.data_type, event.is_on) == (0x81, True, DataType.COLOR, True)
    assert (event.brightness, event.hue, event.saturation, event.hops) == (200, 10, 20, 1)
    assert event.mac_hint == bytes.fromhex("050501")


def test_decode_online_status_ignores_empty_tail() -> None:
    empty_tail = notification(0x80, Opcode.ONLINE_STATUS, bytes.fromhex("81010201800000000000"))
    assert p.decode_notification(empty_tail) == []


def test_decode_device_state_dynamic() -> None:
    (event,) = p.decode_notification(notification(0x82, Opcode.DEVICE_STATE, bytes.fromhex("f1010504710200000302")))
    assert isinstance(event, p.StatusReport)
    assert event.address == 0x82 and event.data_type == DataType.DYNAMIC
    assert (event.effect, event.effect_switch_time, event.is_on) == (Effect.RANDOM_COLORS, 625, True)


def test_status_apply_keeps_other_fields() -> None:
    state = LightState(0x81, hue=10, saturation=20, color_temp=40)
    p.parse_status(0x81, bytes.fromhex("81010201640000000101")).apply_to(state)
    assert (state.is_on, state.brightness, state.hue, state.color_temp) == (True, 100, 10, 40)
    p.parse_status(0x81, bytes.fromhex("81010503e80300000101")).apply_to(state)
    assert state.effect_active and state.effect == Effect.SEVEN_COLORS and state.effect_switch_time == 1000


def test_online_status_does_not_overwrite_hue_sat_or_hops() -> None:
    state = LightState(0x20, online=True, is_on=True, data_type=DataType.COLOR, brightness=90, hue=21, saturation=125)
    state.ttc, state.hops = 1, 2
    # Real lamps report placeholder hue=0, sat=255 and MAC hint bytes 7-9 in 0xDC.
    (report,) = p.decode_notification(notification(0x20, Opcode.ONLINE_STATUS, bytes.fromhex("209703015900ffe46868")))
    assert isinstance(report, p.StatusReport)
    assert report.from_online_status is True
    report.apply_to(state)
    assert (state.online, state.is_on, state.brightness) == (True, True, 0x59)
    assert (state.hue, state.saturation) == (21, 125)
    assert (state.ttc, state.hops) == (1, 2)

    # 0xDB (DEVICE_STATE) carries authoritative hue, saturation, ttc and hops.
    (db_report,) = p.decode_notification(notification(0x20, Opcode.DEVICE_STATE, bytes.fromhex("200103015a06abe40000")))
    assert isinstance(db_report, p.StatusReport)
    assert db_report.from_online_status is False
    db_report.apply_to(state)
    assert (state.brightness, state.hue, state.saturation, state.ttc, state.hops) == (0x5A, 6, 171, 0, 0)


def test_decode_query_responses() -> None:
    (details,) = p.decode_notification(notification(0x81, Opcode.QUERY_RESPONSE, bytes.fromhex("f1060411a4c138010203")))
    assert isinstance(details, DeviceDetails)
    assert details.device_type == DeviceType.LIGHT_RGBWC and details.secondary_type == SecondaryType.FLOOD
    assert details.mac == "A4:C1:38:01:02:03" and details.firmware_version == 17
    assert details.supports_color and details.supports_color_temp and details.is_light

    (name,) = p.decode_notification(notification(0x81, Opcode.QUERY_RESPONSE, b"\xf0Desk\0\0\0\0\0"))
    assert name == p.NameReport(0x81, "Desk")
    (memory,) = p.decode_notification(notification(0x81, Opcode.QUERY_RESPONSE, b"\xf2\x00"))
    assert memory == p.PowerOnMemoryReport(0x81, True)


def test_decode_groups_scenes_time() -> None:
    (groups,) = p.decode_notification(notification(0x81, Opcode.GROUP_INFO, bytes.fromhex("0103ffffffffffff")))
    assert groups == p.GroupReport(0x81, (1, 3))
    (scenes,) = p.decode_notification(notification(0x81, Opcode.SCENE_INFO, bytes.fromhex("020500000000000000aa")))
    assert scenes == p.SceneReport(0x81, (2, 5))
    (time,) = p.decode_notification(notification(0x81, Opcode.TIME_INFO, bytes.fromhex("ea070c130d1e05")))
    assert isinstance(time, p.TimeReport) and time.time == MeshTime(2026, 12, 19, 13, 30, 5)


def test_unknown_notification_passthrough() -> None:
    (event,) = p.decode_notification(notification(0x81, 0x99, b"\x01"))
    assert isinstance(event, p.UnknownNotification) and event.notification.opcode == 0x99
