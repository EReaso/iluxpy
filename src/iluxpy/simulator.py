"""An in-memory iLUX mesh for tests and development.

:class:`SimulatedMesh` behaves like a set of lamps behind one Bluetooth connection: it checks
the login, decrypts and MIC-checks every command, updates lamp state and answers with encrypted
notifications. Plug it into :class:`~iluxpy.IluxMesh` with ``client_factory``:

.. code-block:: python

    sim = SimulatedMesh("191430", "3053", [SimulatedLamp(0x81)])
    mesh = IluxMesh(sim.ble_device, "191430", client_factory=sim.client_factory)

How real lamps answer is inferred from the app. In particular, the simulator pushes a status
report after every state change, which real firmware may or may not do.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from bleak.backends.device import BLEDevice

from .const import (
    ADDRESS_BROADCAST,
    ADDRESS_LOCAL,
    CHAR_COMMAND_UUID,
    CHAR_NOTIFY_UUID,
    CHAR_PAIR_UUID,
    GROUP_ADDRESS_BASE,
    PAIR_OPCODE_FAILED,
    PAIR_OPCODE_REQUEST,
    VENDOR_ID_BYTES,
    DataType,
    DeviceType,
    Opcode,
    QueryType,
    SecondaryType,
    StateCommand,
)
from .crypto import (
    decrypt_command,
    encrypt_notification,
    mac_to_bytes,
    make_pair_request,
    make_pair_response,
    make_session_key,
)
from .models import MeshTime


@dataclass
class SimulatedLamp:
    """One simulated lamp and its state."""

    address: int
    mac: str = ""
    device_type: int = DeviceType.LIGHT_RGBWC
    secondary_type: int = SecondaryType.BULB
    firmware_version: int = 17
    name: str = ""
    online: bool = True
    is_on: bool = False
    data_type: int = DataType.LEVEL
    brightness: int = 255
    hue: int = 0
    saturation: int = 0
    color_temp: int = 50
    effect: int = 0
    effect_switch_time: int = 0
    effect_fade: int = 0
    groups: list[int] = field(default_factory=list)
    scenes: dict[int, bytes] = field(default_factory=dict)
    power_on_memory: bool = True
    time: MeshTime = field(default_factory=lambda: MeshTime(2026, 1, 1, 0, 0, 0))
    mesh_credentials: str | None = None
    """``name + password`` the lamp was told to move to, if any."""

    def __post_init__(self) -> None:
        if not self.mac:
            self.mac = "A4:C1:38:" + ":".join(f"{b:02X}" for b in secrets.token_bytes(3))

    @property
    def mac_bytes(self) -> bytes:
        return bytes.fromhex(self.mac.replace(":", ""))

    def status_block(self) -> bytes:
        """10-byte state block as used by 0xDC / 0xDB."""
        if self.data_type == DataType.DYNAMIC:
            data = [self.effect, self.effect_switch_time & 0xFF, self.effect_switch_time >> 8, self.effect_fade]
        elif self.data_type == DataType.COLOR:
            data = [int(self.is_on), self.brightness, self.hue, self.saturation]
        elif self.data_type == DataType.CCT:
            data = [int(self.is_on), self.brightness, self.color_temp, 0]
        elif self.data_type == DataType.LEVEL:
            data = [int(self.is_on), self.brightness, 0, 0]
        else:
            data = [int(self.is_on), 0, 0, 0]
        return bytes([self.address, int(self.online), self.data_type, *data, self.mac_bytes[-1] or 1, 0x05, 0x01])


class SimulatedMesh:
    """A mesh of :class:`SimulatedLamp` objects reachable through one simulated connection."""

    def __init__(
        self,
        mesh_name: str,
        mesh_password: str,
        lamps: list[SimulatedLamp],
        *,
        connect_mac: str = "A4:C1:38:00:00:01",
        report_on_change: bool = True,
    ) -> None:
        self.mesh_name = mesh_name
        self.mesh_password = mesh_password
        self.lamps = lamps
        self.connect_mac = connect_mac
        self.report_on_change = report_on_change
        self.commands: list[tuple[int, int, bytes]] = []
        """Every decrypted command as ``(destination, opcode, params)``."""
        self.client: SimulatedClient | None = None
        self.ble_device = BLEDevice(connect_mac, mesh_name, None)

    async def client_factory(self, ble_device: BLEDevice, disconnected_callback: Callable[[Any], None]) -> Any:
        self.client = SimulatedClient(self, disconnected_callback)
        return self.client

    def lamp(self, address: int) -> SimulatedLamp | None:
        return next((lamp for lamp in self.lamps if lamp.address == address), None)

    def targets(self, destination: int) -> list[SimulatedLamp]:
        if destination == ADDRESS_BROADCAST:
            return list(self.lamps)
        if destination == ADDRESS_LOCAL:
            return self.lamps[:1]
        if destination >= GROUP_ADDRESS_BASE:
            group = destination - GROUP_ADDRESS_BASE
            return [lamp for lamp in self.lamps if group in lamp.groups]
        return [lamp for lamp in self.lamps if lamp.address == destination]


class SimulatedClient:
    """Stands in for a :class:`bleak.BleakClient` connected to a lamp of a :class:`SimulatedMesh`."""

    def __init__(self, mesh: SimulatedMesh, disconnected_callback: Callable[[Any], None]) -> None:
        self.mesh = mesh
        self._disconnected_callback = disconnected_callback
        self.is_connected = True
        self.session_key: bytes | None = None
        self._pair_response = b""
        self._notify: Callable[[Any, bytearray], None] | None = None
        self._forwarding = False
        self._mac = mac_to_bytes(mesh.connect_mac)
        self.writes: list[tuple[str, bytes]] = []

    # --- BleakClient API --------------------------------------------------------------------------

    async def write_gatt_char(self, char_specifier: Any, data: Any, response: bool | None = None) -> None:
        self._check_connected()
        char, data = str(char_specifier), bytes(data)
        self.writes.append((char, data))
        if char == CHAR_PAIR_UUID:
            self._handle_pair(data)
        elif char == CHAR_NOTIFY_UUID and data == b"\x01":
            self._forwarding = True
            for lamp in self.mesh.lamps:
                self.push(lamp.address, Opcode.ONLINE_STATUS, lamp.status_block())
        elif char == CHAR_COMMAND_UUID:
            self._handle_command(data)
        else:
            raise AssertionError(f"unexpected write to {char}: {data.hex()}")

    async def read_gatt_char(self, char_specifier: Any, **kwargs: Any) -> bytearray:
        self._check_connected()
        if str(char_specifier) != CHAR_PAIR_UUID:
            raise AssertionError(f"unexpected read of {char_specifier}")
        return bytearray(self._pair_response)

    async def start_notify(self, char_specifier: Any, callback: Any, **kwargs: Any) -> None:
        self._check_connected()
        assert str(char_specifier) == CHAR_NOTIFY_UUID
        self._notify = callback

    async def disconnect(self) -> bool:
        if self.is_connected:
            self.is_connected = False
            self._disconnected_callback(self)
        return True

    # --- Simulation -------------------------------------------------------------------------------

    def drop_connection(self) -> None:
        """Simulate the lamp going out of range."""
        if self.is_connected:
            self.is_connected = False
            self._disconnected_callback(self)

    def push(self, source: int, opcode: int, params: bytes) -> None:
        """Send an encrypted notification from lamp ``source``."""
        if self._notify is None or self.session_key is None or not self._forwarding:
            return
        plain = bytearray(20)
        plain[0:3] = secrets.token_bytes(3)
        plain[3] = source & 0xFF
        plain[7] = opcode
        plain[8:10] = VENDOR_ID_BYTES
        plain[10 : 10 + len(params)] = params[:10]
        self._notify(CHAR_NOTIFY_UUID, bytearray(encrypt_notification(self.session_key, self._mac, bytes(plain))))

    def _check_connected(self) -> None:
        if not self.is_connected:
            raise ConnectionError("simulated lamp is disconnected")

    def _handle_pair(self, request: bytes) -> None:
        assert request[0] == PAIR_OPCODE_REQUEST and len(request) == 17, request.hex()
        login_random = request[1:9]
        expected = make_pair_request(self.mesh.mesh_name, self.mesh.mesh_password, login_random)
        if request != expected:
            self._pair_response = bytes([PAIR_OPCODE_FAILED]) + bytes(16)
            return
        device_random = secrets.token_bytes(8)
        self._pair_response = make_pair_response(self.mesh.mesh_name, self.mesh.mesh_password, device_random)
        self.session_key = make_session_key(self.mesh.mesh_name, self.mesh.mesh_password, login_random, device_random)

    def _handle_command(self, packet: bytes) -> None:
        assert self.session_key is not None, "command before login"
        assert len(packet) == 20, packet.hex()
        plain = decrypt_command(self.session_key, self._mac, packet)
        assert plain is not None, f"command failed MIC check: {packet.hex()}"
        assert plain[8:10] == VENDOR_ID_BYTES, plain.hex()
        destination = int.from_bytes(plain[5:7], "little")
        opcode, params = plain[7], plain[10:20]
        self.mesh.commands.append((destination, opcode, params))
        for lamp in self.mesh.targets(destination):
            self._apply(lamp, opcode, params)

    def _report(self, lamp: SimulatedLamp) -> None:
        if self.mesh.report_on_change:
            self.push(lamp.address, Opcode.ONLINE_STATUS, lamp.status_block())

    def _apply(self, lamp: SimulatedLamp, opcode: int, params: bytes) -> None:
        if opcode == Opcode.STATE_SET:
            self._apply_state(lamp, params)
            self._report(lamp)
        elif opcode == Opcode.QUERY:
            kind = params[1]
            if kind == QueryType.DEVICE_DETAIL:
                prefix = params[2:5]
                if any(prefix) and prefix != lamp.status_block()[7:10]:
                    return
                detail = bytes([QueryType.DEVICE_DETAIL, lamp.device_type, lamp.secondary_type, lamp.firmware_version])
                self.push(lamp.address, Opcode.QUERY_RESPONSE, detail + lamp.mac_bytes)
                self.push(lamp.address, Opcode.DEVICE_STATE, lamp.status_block())
            elif kind == QueryType.DEVICE_NAME:
                self.push(lamp.address, Opcode.QUERY_RESPONSE, bytes([QueryType.DEVICE_NAME]) + lamp.name.encode())
            elif kind == QueryType.POWER_ON_MEMORY:
                value = 0 if lamp.power_on_memory else 1
                self.push(lamp.address, Opcode.QUERY_RESPONSE, bytes([QueryType.POWER_ON_MEMORY, value]))
        elif opcode == Opcode.DEVICE_INFO_GET:
            self.push(lamp.address, Opcode.DEVICE_STATE, lamp.status_block())
        elif opcode == Opcode.BROADCAST_FIND:
            self.push(lamp.address, Opcode.ONLINE_STATUS, lamp.status_block())
        elif opcode == Opcode.DEVICE_NAME_SET:
            lamp.name = params[:9].rstrip(b"\0").decode()
        elif opcode == Opcode.POWER_ON_MEMORY_SET:
            lamp.power_on_memory = params[0] == 0
        elif opcode == Opcode.GROUP_SET:
            group = int.from_bytes(params[1:3], "little") - GROUP_ADDRESS_BASE
            if params[0] and group not in lamp.groups:
                lamp.groups.append(group)
            elif not params[0] and group in lamp.groups:
                lamp.groups.remove(group)
        elif opcode == Opcode.GROUP_GET:
            self.push(lamp.address, Opcode.GROUP_INFO, bytes((lamp.groups + [0xFF] * 8)[:8]) + b"\0\0")
        elif opcode == Opcode.SCENE_EDIT:
            if params[0] == 1:
                lamp.scenes[params[1]] = bytes(params[2:])
            else:
                lamp.scenes.pop(params[1], None)
        elif opcode == Opcode.SCENE_CALL:
            stored = lamp.scenes.get(params[0])
            if stored is not None:
                self._apply_scene(lamp, stored)
                self._report(lamp)
        elif opcode == Opcode.SCENE_GET:
            ids = (sorted(lamp.scenes) + [0] * 8)[:8]
            self.push(lamp.address, Opcode.SCENE_INFO, bytes([*ids, 0, 0xAA]))
        elif opcode == Opcode.TIME_SET:
            lamp.time = MeshTime.from_params(params)
        elif opcode == Opcode.TIME_GET:
            self.push(lamp.address, Opcode.TIME_INFO, lamp.time.to_params())
        elif opcode == Opcode.DEVICE_ADDRESS_SET:
            if params[2:8] == lamp.mac_bytes:
                lamp.address = int.from_bytes(params[0:2], "little")
                self.push(lamp.address, Opcode.DEVICE_ADDRESS_INFO, params[:8])
        elif opcode == Opcode.MESH_CREDENTIALS_SET:
            lamp.mesh_credentials = params.rstrip(b"\0").decode()
        elif opcode == Opcode.KICK_OUT:
            self.mesh.lamps.remove(lamp)

    @staticmethod
    def _apply_state(lamp: SimulatedLamp, params: bytes) -> None:
        cmd = params[0]
        if cmd == StateCommand.SWITCH:
            lamp.is_on = bool(params[1])
        elif cmd == StateCommand.LEVEL:
            lamp.brightness = params[1]
            if lamp.data_type in (DataType.SWITCH, DataType.DYNAMIC):
                lamp.data_type = DataType.LEVEL
        elif cmd == StateCommand.LEVEL_AND_SWITCH:
            lamp.brightness, lamp.is_on = params[1], bool(params[2])
            if lamp.data_type in (DataType.SWITCH, DataType.DYNAMIC):
                lamp.data_type = DataType.LEVEL
        elif cmd == StateCommand.COLOR:
            lamp.hue, lamp.saturation, lamp.data_type = params[1], params[2], DataType.COLOR
        elif cmd == StateCommand.COLOR_AND_SWITCH:
            lamp.hue, lamp.saturation, lamp.is_on = params[1], params[2], bool(params[3])
            lamp.data_type = DataType.COLOR
        elif cmd == StateCommand.COLOR_AND_LEVEL:
            lamp.hue, lamp.saturation, lamp.brightness, lamp.is_on = params[1], params[2], params[3], bool(params[4])
            lamp.data_type = DataType.COLOR
        elif cmd == StateCommand.SWITCH_AND_CCT:
            lamp.color_temp, lamp.is_on, lamp.data_type = params[1], bool(params[2]), DataType.CCT
        elif cmd == StateCommand.MODE:
            lamp.effect = params[1]
            lamp.effect_switch_time = params[2] | (params[3] << 8)
            lamp.effect_fade = params[4]
            lamp.data_type, lamp.is_on = DataType.DYNAMIC, True
        elif cmd == StateCommand.MODE_CLOSE:
            lamp.data_type = DataType.COLOR

    @staticmethod
    def _apply_scene(lamp: SimulatedLamp, stored: bytes) -> None:
        data_type = stored[0]
        lamp.data_type = data_type
        if data_type == DataType.DYNAMIC:
            lamp.effect, lamp.effect_switch_time, lamp.effect_fade = stored[1], stored[2] | (stored[3] << 8), stored[4]
            lamp.is_on = True
            return
        lamp.is_on = bool(stored[1])
        if data_type in (DataType.LEVEL, DataType.COLOR, DataType.CCT):
            lamp.brightness = stored[2]
        if data_type == DataType.COLOR:
            lamp.hue, lamp.saturation = stored[3], stored[4]
        elif data_type == DataType.CCT:
            lamp.color_temp = stored[3]
