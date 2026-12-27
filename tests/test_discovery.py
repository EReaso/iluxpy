from __future__ import annotations

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from iluxpy.discovery import parse_advertisement


def advert(name: str | None, manufacturer: dict[int, bytes], rssi: int = -60) -> AdvertisementData:
    return AdvertisementData(
        local_name=name,
        manufacturer_data=manufacturer,
        service_data={},
        service_uuids=[],
        tx_power=None,
        rssi=rssi,
        platform_data=(),
    )


DEVICE = BLEDevice("A4:C1:38:01:02:03", None, None)
# mesh uuid 0x0001, mac 03 02 01 38, product 0x0004, status 0x01, mesh address 0x0081
PAYLOAD = bytes.fromhex("0100030201380400018100")


def test_parse_lamp_advertisement() -> None:
    adv = parse_advertisement(DEVICE, advert("191430", {0x0211: PAYLOAD}))
    assert adv is not None
    assert adv.mesh_name == "191430" and adv.mesh_address == 0x81
    assert adv.mesh_uuid == 1 and adv.product_uuid == 4 and adv.status == 1
    assert adv.mac_bytes == bytes.fromhex("03020138")
    assert adv.derived_password == "3053" and not adv.is_unprovisioned


def test_parse_unprovisioned_lamp() -> None:
    adv = parse_advertisement(DEVICE, advert("LEMesh", {0x0211: PAYLOAD}))
    assert adv is not None and adv.is_unprovisioned and adv.derived_password == "5188"


def test_parse_passive_lamp_advertisement() -> None:
    passive = bytes.fromhex("110203020138")
    adv = parse_advertisement(DEVICE, advert("261638", {0x0211: passive}))
    assert adv is not None
    assert adv.mesh_name == "261638" and adv.mesh_address is None
    assert adv.mesh_uuid == 0x0211 and adv.mac_bytes == bytes.fromhex("03020138")
    assert adv.derived_password == "0871"


def test_ignore_other_devices() -> None:
    assert parse_advertisement(DEVICE, advert("191430", {})) is None
    assert parse_advertisement(DEVICE, advert("191430", {0x004C: PAYLOAD})) is None
    assert parse_advertisement(DEVICE, advert("191430", {0x0211: PAYLOAD[:5]})) is None
    assert parse_advertisement(DEVICE, advert("191430", {0x0211: PAYLOAD[:6]})) is None
    assert parse_advertisement(DEVICE, advert(None, {0x0211: PAYLOAD})) is None
