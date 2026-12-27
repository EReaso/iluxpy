"""Finding iLUX Mesh lamps by their Bluetooth advertisements.

Lamps advertise the mesh name as their local name, plus Telink manufacturer data (company ID
``0x0211``) whose bytes, after the company ID, are::

    0-1  mesh UUID         6-7  product UUID
    2-5  MAC (4 bytes)     8    status
                           9-10 mesh address (little-endian)

(``MeshScan1.filter`` in the app.)
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass

from bleak import BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from .const import VENDOR_ID, VENDOR_ID_BYTES
from .credentials import derive_password, is_default_mesh

MANUFACTURER_DATA_LENGTH = 11
PASSIVE_MANUFACTURER_DATA_LENGTH = 6


@dataclass(frozen=True, slots=True)
class IluxAdvertisement:
    """What a lamp says about itself before connecting."""

    address: str
    """Bluetooth address (a MAC on Linux/Windows, a UUID on macOS)."""
    mesh_name: str | None
    mesh_address: int | None
    mesh_uuid: int | None
    product_uuid: int | None
    status: int | None
    mac_bytes: bytes | None
    """Four MAC bytes from the advertisement, in the order the lamp sends them."""
    rssi: int | None

    @property
    def is_unprovisioned(self) -> bool:
        """True if the lamp is in the default mesh (new or factory reset)."""
        return is_default_mesh(self.mesh_name)

    @property
    def derived_password(self) -> str | None:
        """The password, if this is the default mesh or an app-generated one."""
        return derive_password(self.mesh_name) if self.mesh_name else None


def parse_advertisement(device: BLEDevice, adv: AdvertisementData) -> IluxAdvertisement | None:
    """Return details if ``adv`` looks like an iLUX Mesh lamp, otherwise ``None``.

    Lamps broadcast a 6-byte Telink record (``11 02`` + 4 MAC bytes) in passive adverts and a
    longer 11+ byte record (adding product UUID, status and mesh address) in active scan
    responses. Both are accepted; passive adverts leave ``mesh_address``, ``product_uuid`` and
    ``status`` as ``None``.
    """
    data = adv.manufacturer_data.get(VENDOR_ID)
    if data is None or len(data) < PASSIVE_MANUFACTURER_DATA_LENGTH:
        return None
    name = adv.local_name or device.name
    if not name:
        return None
    if len(data) >= MANUFACTURER_DATA_LENGTH:
        return IluxAdvertisement(
            address=device.address,
            mesh_name=name,
            mesh_address=data[9] | (data[10] << 8),
            mesh_uuid=data[0] | (data[1] << 8),
            product_uuid=data[6] | (data[7] << 8),
            status=data[8],
            mac_bytes=bytes(data[2:6]),
            rssi=adv.rssi,
        )
    if data[:2] != VENDOR_ID_BYTES:
        return None
    return IluxAdvertisement(
        address=device.address,
        mesh_name=name,
        mesh_address=None,
        mesh_uuid=data[0] | (data[1] << 8),
        product_uuid=None,
        status=None,
        mac_bytes=bytes(data[2:6]),
        rssi=adv.rssi,
    )


async def discover(
    timeout: float = 10.0,
    mesh_name: str | None = None,
    *,
    stop_when: Callable[[dict[str, tuple[BLEDevice, IluxAdvertisement]]], bool] | None = None,
) -> list[tuple[BLEDevice, IluxAdvertisement]]:
    """Scan for lamps, strongest signal first.

    ``mesh_name`` limits results to one mesh. ``stop_when`` can end the scan early; it is called
    with everything found so far after each new advertisement.
    """
    found: dict[str, tuple[BLEDevice, IluxAdvertisement]] = {}
    done = asyncio.Event()

    def on_advert(device: BLEDevice, adv: AdvertisementData) -> None:
        parsed = parse_advertisement(device, adv)
        if parsed is None or (mesh_name is not None and parsed.mesh_name != mesh_name):
            return
        found[device.address] = (device, parsed)
        if stop_when is not None and stop_when(found):
            done.set()

    async with BleakScanner(detection_callback=on_advert):
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(done.wait(), timeout)
    return sorted(found.values(), key=lambda item: -(item[1].rssi if item[1].rssi is not None else -999))


async def find_mesh_device(
    mesh_name: str, timeout: float = 10.0, address: str | None = None
) -> tuple[BLEDevice, IluxAdvertisement] | None:
    """Find a lamp to connect to: ``address`` if given, else the strongest in ``mesh_name``."""
    if address is not None:
        address = address.upper()
        results = await discover(timeout, mesh_name, stop_when=lambda found: any(a.upper() == address for a in found))
        return next((r for r in results if r[0].address.upper() == address), None)
    # Collect for a short while so we can pick the strongest signal, but not the whole timeout.
    results = await discover(min(timeout, 4.0), mesh_name)
    if not results and timeout > 4.0:
        results = await discover(timeout - 4.0, mesh_name, stop_when=lambda found: bool(found))
    return results[0] if results else None
