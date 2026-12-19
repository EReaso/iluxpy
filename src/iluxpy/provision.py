"""Adding new lamps to a mesh (experimental).

New and factory-reset lamps sit in the default mesh ``LEMesh`` / ``5188``, often several with
the same mesh address. The app adds them like this (``AppMesh`` scan mode / ``ScanFragment``):

1. Connect to a lamp in the default mesh and collect online-status reports.
2. Ask each reported lamp for its details, targeting it with the MAC hint from its report, to
   learn its full MAC.
3. Give each lamp a unique mesh address with :data:`~iluxpy.const.Opcode.DEVICE_ADDRESS_SET`,
   which carries the MAC, so only that lamp changes when addresses collide.
4. Send each lamp the target mesh name + password
   (:data:`~iluxpy.const.Opcode.MESH_CREDENTIALS_SET`), about 400 ms apart. The lamps then leave
   the default mesh and show up in the target mesh.

This module follows those steps, but it has not been tested against real lamps yet.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from . import protocol as p
from .const import DEFAULT_MESH_NAME, MAX_PROVISION_CREDENTIALS_LENGTH
from .exceptions import IluxError, InvalidCredentialsError, ResponseTimeoutError
from .mesh import IluxMesh
from .models import DeviceDetails

_LOGGER = logging.getLogger(__name__)

PROVISION_DELAY = 0.4


@dataclass(frozen=True, slots=True)
class ProvisionedLamp:
    old_address: int
    new_address: int
    details: DeviceDetails


def address_candidates() -> Iterator[int]:
    """Addresses in the order the app hands them out (``getNewShortAddr``): 0x80-0xFF, then 0x01-0x7E."""
    yield from range(0x80, 0x100)
    yield from range(0x01, 0x7F)


def allocate_addresses(count: int, used: Iterable[int]) -> list[int]:
    """Pick ``count`` free mesh addresses."""
    taken = set(used)
    picked: list[int] = []
    for address in address_candidates():
        if len(picked) == count:
            break
        if address not in taken:
            picked.append(address)
            taken.add(address)
    if len(picked) < count:
        raise IluxError("no free mesh addresses left")
    return picked


async def provision(
    mesh: IluxMesh,
    target_name: str,
    target_password: str,
    *,
    used_addresses: Iterable[int] = (),
    scan_time: float = 5.0,
    response_timeout: float = 3.0,
) -> list[ProvisionedLamp]:
    """Move every lamp reachable from ``mesh`` (connected to the default mesh) into another mesh.

    ``used_addresses`` are addresses already taken in the target mesh; new lamps get others.
    """
    if mesh.mesh_name != DEFAULT_MESH_NAME:
        raise IluxError(f"connect to the default mesh {DEFAULT_MESH_NAME!r} to add lamps")
    if len((target_name + target_password).encode()) > MAX_PROVISION_CREDENTIALS_LENGTH:
        raise InvalidCredentialsError("target mesh name + password must be at most 10 bytes")
    p.set_mesh_credentials(target_name, target_password)  # validate early

    reports = await mesh.collect(p.find_devices(), lambda e: isinstance(e, p.StatusReport) and e.online, scan_time)
    seen: dict[bytes, p.StatusReport] = {}
    for report in reports:
        assert isinstance(report, p.StatusReport)
        seen.setdefault(report.mac_hint or bytes([report.address]), report)
    for light in mesh.lights.values():
        if light.online:
            seen.setdefault(bytes([light.address]), p.StatusReport(light.address, True, 0))
    _LOGGER.debug("provision: %d lamp(s) reported", len(seen))

    lamps: list[tuple[p.StatusReport, DeviceDetails]] = []
    for report in seen.values():
        try:
            event = await mesh.request(
                p.get_device_details(report.mac_hint),
                report.address,
                lambda e, a=report.address: isinstance(e, DeviceDetails) and e.address == a,  # type: ignore[misc]
                response_timeout,
            )
        except ResponseTimeoutError:
            _LOGGER.warning("provision: lamp 0x%02X did not send its details; skipping", report.address)
            continue
        assert isinstance(event, DeviceDetails)
        if all(d.mac_bytes != event.mac_bytes for _, d in lamps):
            lamps.append((report, event))

    new_addresses = allocate_addresses(len(lamps), used_addresses)
    results: list[ProvisionedLamp] = []
    for (report, details), new_address in zip(lamps, new_addresses, strict=True):
        if new_address != report.address:
            await mesh.send(p.set_address(new_address, details.mac_bytes), report.address)
            await asyncio.sleep(PROVISION_DELAY)
        results.append(ProvisionedLamp(report.address, new_address, details))

    for lamp in results:
        await mesh.send(p.set_mesh_credentials(target_name, target_password), lamp.new_address)
        await asyncio.sleep(PROVISION_DELAY)
    return results
