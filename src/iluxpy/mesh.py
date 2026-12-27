"""Connection to an iLUX Mesh network.

You connect to one lamp over Bluetooth and log in with the mesh name and password; that lamp
then relays commands to, and status from, every other lamp in the mesh.

.. code-block:: python

    async with IluxMesh(ble_device, "191430") as mesh:   # password derived from the name
        await mesh.wait_for_lights()
        await mesh.turn_on(brightness=128)                # every lamp
        await mesh.set_rgb(255, 80, 0, address=0x81)       # one lamp
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from typing import Any, Protocol, TypeVar

from bleak.backends.device import BLEDevice
from bleak.exc import BleakCharacteristicNotFoundError, BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from . import protocol as p
from .color import hs_to_bytes, hs_to_rgb, rgb_to_hs_bytes
from .const import (
    ADDRESS_BROADCAST,
    CCCD_UUID,
    CHAR_COMMAND_UUID,
    CHAR_NOTIFY_UUID,
    CHAR_PAIR_UUID,
    EFFECT_SWITCH_TIME_MAX,
    EFFECT_SWITCH_TIME_MIN,
    GROUP_ADDRESS_BASE,
    DataType,
    Effect,
)
from .credentials import derive_password
from .crypto import (
    SequenceCounter,
    build_command,
    check_pair_response,
    decrypt_notification,
    encrypt_command,
    mac_to_bytes,
    make_pair_request,
    new_login_random,
    pad_credential,
)
from .discovery import IluxAdvertisement
from .exceptions import InvalidCredentialsError, NotConnectedError, ProtocolError, ResponseTimeoutError
from .models import DeviceDetails, Light, LightState, MeshTime

_LOGGER = logging.getLogger(__name__)
_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")

DEFAULT_RESPONSE_TIMEOUT = 5.0


class _BluezFakeCccdError(ProtocolError):
    """Unpatched BlueZ synthesized a 0x2902 CCCD over the 0x2901 'Status' descriptor."""


def _proxy_client_class() -> type[BleakClientWithServiceCache]:
    """Return a BleakClientWithServiceCache subclass that skips local BlueZ scanners."""

    class _ProxyBleakClient(BleakClientWithServiceCache):
        def _async_get_backend_for_ble_device(self, manager: Any, scanner: Any, ble_device: BLEDevice) -> Any:
            if getattr(scanner, "connector", None) is None:
                return None
            return super()._async_get_backend_for_ble_device(manager, scanner, ble_device)  # type: ignore[misc]

    return _ProxyBleakClient


EventCallback = Callable[[p.Event], None]
LightCallback = Callable[[Light], None]
_T = TypeVar("_T")


class _GattClient(Protocol):
    """The parts of :class:`bleak.BleakClient` that :class:`IluxMesh` uses."""

    @property
    def is_connected(self) -> bool: ...

    async def write_gatt_char(self, char_specifier: Any, data: Any, response: bool | None = None) -> None: ...

    async def read_gatt_char(self, char_specifier: Any, **kwargs: Any) -> bytearray: ...

    async def start_notify(self, char_specifier: Any, callback: Any, **kwargs: Any) -> None: ...

    async def disconnect(self) -> Any: ...


ClientFactory = Callable[[BLEDevice, Callable[[Any], None]], Awaitable[_GattClient]]
"""``async def factory(ble_device, disconnected_callback) -> client``."""


def effect_speed_to_switch_time(speed: float) -> int:
    """Map the app's effect speed slider (0 = slow, 100 = fast) to a step time."""
    if not 0 <= speed <= 100:
        raise ValueError("speed must be 0-100")
    return int((10.0 - speed / 100.0 * 7.0) ** 4)


def switch_time_to_effect_speed(switch_time: int) -> int:
    """Inverse of :func:`effect_speed_to_switch_time`, clamped to 0-100."""
    switch_time = min(max(switch_time, EFFECT_SWITCH_TIME_MIN), EFFECT_SWITCH_TIME_MAX)
    return min(max(round((10.0 - switch_time**0.25) / 7.0 * 100.0), 0), 100)


class IluxMesh:
    """A logged-in connection to an iLUX Mesh network through one lamp."""

    def __init__(
        self,
        ble_device: BLEDevice,
        mesh_name: str,
        mesh_password: str | None = None,
        *,
        mac: str | None = None,
        advertisement: IluxAdvertisement | None = None,
        client_factory: ClientFactory | None = None,
    ) -> None:
        """Create a connection object; nothing happens until :meth:`connect`.

        ``mesh_password`` may be omitted for the default mesh and app-generated mesh names.
        ``mac`` is the lamp's MAC address. It is needed for encryption and is taken from
        ``ble_device.address`` when that is a MAC (Linux, Windows, ESPHome proxies). On macOS,
        where addresses are UUIDs, pass ``mac`` or an ``advertisement``.
        ``client_factory`` replaces the Bluetooth connection, for tests and simulators.
        """
        password = mesh_password if mesh_password is not None else derive_password(mesh_name)
        if password is None:
            raise InvalidCredentialsError(f"no password given and none can be derived for mesh {mesh_name!r}")
        pad_credential(mesh_name)
        pad_credential(password)
        self._ble_device = ble_device
        self._mesh_name = mesh_name
        self._mesh_password = password
        self._mac_bytes = self._resolve_mac(ble_device, mac, advertisement)
        self._client_factory = client_factory
        self._client: _GattClient | None = None
        self._session_key: bytes | None = None
        self._sequence = SequenceCounter()
        self._connect_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._lights: dict[int, Light] = {}
        self._mac_hints: dict[int, bytes] = {}
        self._event_callbacks: list[EventCallback] = []
        self._light_callbacks: dict[int | None, list[LightCallback]] = {}
        self._connection_callbacks: list[Callable[[bool], None]] = []
        self._waiters: list[tuple[Callable[[p.Event], bool], asyncio.Future[p.Event]]] = []
        self._collectors: list[tuple[Callable[[p.Event], bool], list[p.Event]]] = []

    @staticmethod
    def _resolve_mac(ble_device: BLEDevice, mac: str | None, advertisement: IluxAdvertisement | None) -> bytes:
        if mac is not None:
            return mac_to_bytes(mac)
        if _MAC_RE.match(ble_device.address):
            return mac_to_bytes(ble_device.address)
        if advertisement is not None and advertisement.mac_bytes:
            # Telink adverts carry the low MAC bytes least-significant first, which is the
            # order the nonce uses.
            return advertisement.mac_bytes.ljust(6, b"\0")
        raise ValueError(f"{ble_device.address!r} is not a MAC address; pass mac= or advertisement= (needed on macOS)")

    # --- Properties -------------------------------------------------------------------------------

    @property
    def mesh_name(self) -> str:
        return self._mesh_name

    @property
    def address(self) -> str:
        """Bluetooth address of the lamp we connect through."""
        return self._ble_device.address

    @property
    def connected(self) -> bool:
        return self._client is not None and self._client.is_connected and self._session_key is not None

    @property
    def lights(self) -> dict[int, Light]:
        """Every lamp heard from so far, by mesh address."""
        return dict(self._lights)

    def get_light(self, address: int) -> Light | None:
        return self._lights.get(address)

    def set_ble_device(self, ble_device: BLEDevice) -> None:
        """Use a newer :class:`BLEDevice` for the next connection (e.g. from Home Assistant)."""
        self._ble_device = ble_device
        if _MAC_RE.match(ble_device.address):
            self._mac_bytes = mac_to_bytes(ble_device.address)

    # --- Callbacks --------------------------------------------------------------------------------

    def register_callback(self, callback: EventCallback) -> Callable[[], None]:
        """Call ``callback(event)`` for every decoded notification. Returns an unsubscribe function."""
        self._event_callbacks.append(callback)
        return lambda: self._event_callbacks.remove(callback)

    def register_light_callback(self, callback: LightCallback, address: int | None = None) -> Callable[[], None]:
        """Call ``callback(light)`` when a lamp's information changes (all lamps if ``address`` is None)."""
        self._light_callbacks.setdefault(address, []).append(callback)
        return lambda: self._light_callbacks[address].remove(callback)

    def register_connection_callback(self, callback: Callable[[bool], None]) -> Callable[[], None]:
        """Call ``callback(connected)`` when the connection is established or lost."""
        self._connection_callbacks.append(callback)
        return lambda: self._connection_callbacks.remove(callback)

    # --- Connection -------------------------------------------------------------------------------

    async def __aenter__(self) -> IluxMesh:
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.disconnect()

    async def connect(self) -> None:
        """Connect, log in and subscribe to status notifications. Does nothing if connected."""
        async with self._connect_lock:
            if self.connected:
                return
            attempts = 2 if self._client_factory is None else 1
            skip_bluez = False
            bluez_err: _BluezFakeCccdError | None = None
            attempt = 0
            while attempt < attempts:
                try:
                    client = await self._open_client(skip_bluez=skip_bluez)
                except BleakError:
                    if bluez_err is not None:
                        raise bluez_err from None
                    raise
                try:
                    await self._login(client)
                    await self._start_notify(client)
                    # Ask the connected lamp to start forwarding mesh status (MeshAdapter.onLogin).
                    await client.write_gatt_char(CHAR_NOTIFY_UUID, b"\x01", response=True)
                except _BluezFakeCccdError as err:
                    self._session_key = None
                    with contextlib.suppress(Exception):
                        await client.disconnect()
                    if (
                        not skip_bluez
                        and self._client_factory is None
                        and hasattr(client, "_async_get_backend_for_ble_device")
                    ):
                        _LOGGER.debug(
                            "%s: local BlueZ hit #2383; retrying through a Bluetooth proxy",
                            self.address,
                        )
                        skip_bluez = True
                        bluez_err = err
                        continue
                    raise
                except BleakCharacteristicNotFoundError as err:
                    self._session_key = None
                    with contextlib.suppress(Exception):
                        if hasattr(client, "clear_cache"):
                            await client.clear_cache()
                    with contextlib.suppress(Exception):
                        await client.disconnect()
                    attempt += 1
                    if attempt < attempts:
                        _LOGGER.debug(
                            "%s: missing iLUX characteristic (%s); cleared GATT cache and retrying",
                            self.address,
                            err,
                        )
                        await asyncio.sleep(0.5)
                        continue
                    raise
                except BleakError as err:
                    self._session_key = None
                    with contextlib.suppress(Exception):
                        await client.disconnect()
                    attempt += 1
                    if attempt < attempts:
                        _LOGGER.debug("%s: transient BLE error during login (%s); retrying once", self.address, err)
                        await asyncio.sleep(0.5)
                        continue
                    raise
                except BaseException:
                    self._session_key = None
                    with contextlib.suppress(Exception):
                        await client.disconnect()
                    raise
                self._client = client
                _LOGGER.debug("%s: logged in to mesh %r", self.address, self._mesh_name)
                break
        self._fire_connection(True)

    async def _open_client(self, *, skip_bluez: bool = False) -> _GattClient:
        if self._client_factory is not None:
            return await self._client_factory(self._ble_device, self._on_disconnected)
        client_class = _proxy_client_class() if skip_bluez else BleakClientWithServiceCache
        return await establish_connection(
            client_class,
            self._ble_device,
            f"iLUX {self._mesh_name} ({self._ble_device.address})",
            disconnected_callback=self._on_disconnected,
            ble_device_callback=lambda: self._ble_device,
        )

    async def _login(self, client: _GattClient) -> None:
        login_random = new_login_random()
        request = make_pair_request(self._mesh_name, self._mesh_password, login_random)
        await client.write_gatt_char(CHAR_PAIR_UUID, request, response=True)
        response = await client.read_gatt_char(CHAR_PAIR_UUID)
        self._session_key = check_pair_response(self._mesh_name, self._mesh_password, login_random, response)

    async def _start_notify(self, client: _GattClient) -> None:
        """Subscribe to status notifications, handling Telink's missing 0x2902 CCCD.

        iLUX (Telink TLSR825x) lamps declare ``CHAR_NOTIFY_UUID`` with the ``notify`` property
        and only a ``0x2901`` User Description ("Status"), omitting the standard ``0x2902`` CCCD.
        Notifications are enabled by writing ``0x01`` to ``CHAR_NOTIFY_UUID`` itself.

        - Unpatched BlueZ synthesizes a fake ``0x2902`` at the ``0x2901`` handle (BlueZ #2383);
          writing it via ``StartNotify`` hangs for 30 s and tears down the link. Detect that
          beforehand so we fail fast with a clear error.
        - ``bleak-esphome`` before PR #450 refuses ``start_notify`` when no ``0x2902`` exists.
          When using ``ESPHomeClient`` without a CCCD, subscribe directly on the proxy without
          writing a CCCD, storing the cancel callback where ``stop_notify``/disconnect clean it up.
        """
        backend = getattr(client, "_backend", None)
        backend_names = {cls.__name__ for cls in type(backend).__mro__} if backend is not None else set()
        services = getattr(client, "services", None)
        char = services.get_characteristic(CHAR_NOTIFY_UUID) if services is not None else None
        cccd = char.get_descriptor(CCCD_UUID) if char is not None else None

        if "BleakClientBlueZDBus" in backend_names and cccd is not None:
            try:
                value = bytes(await client.read_gatt_descriptor(cccd.handle))  # type: ignore[attr-defined]
            except Exception:
                value = b""
            if value and len(value) != 2:
                raise _BluezFakeCccdError(
                    f"{self.address}: BlueZ misidentified handle 0x{cccd.handle:04x} ({value!r}) "
                    "as a 0x2902 CCCD (BlueZ issue #2383); patch BlueZ or connect via an ESPHome Bluetooth proxy"
                )

        if "ESPHomeClient" in backend_names and char is not None and cccd is None:
            api_client = getattr(backend, "_client", None)
            notify_cancels = getattr(backend, "_notify_cancels", None)
            address_as_int = getattr(backend, "_address_as_int", None)
            if (
                api_client is not None
                and hasattr(api_client, "bluetooth_gatt_start_notify")
                and isinstance(notify_cancels, dict)
                and isinstance(address_as_int, int)
                and char.handle not in notify_cancels
            ):
                _LOGGER.debug(
                    "%s: %s has no 0x2902 CCCD; subscribing via ESPHome proxy without CCCD write",
                    self.address,
                    CHAR_NOTIFY_UUID,
                )
                notify_cancels[char.handle] = await api_client.bluetooth_gatt_start_notify(
                    address_as_int,
                    char.handle,
                    lambda _handle, data: self._on_notification(char, bytearray(data)),
                    30.0,
                )
                return

        await client.start_notify(CHAR_NOTIFY_UUID, self._on_notification)

    async def disconnect(self) -> None:
        """Close the connection."""
        async with self._connect_lock:
            client, self._client = self._client, None
            self._session_key = None
            if client is not None:
                with contextlib.suppress(Exception):
                    await client.disconnect()
        if client is not None:
            self._fire_connection(False)

    def _on_disconnected(self, _client: Any) -> None:
        was_connected = self._client is not None
        self._client = None
        self._session_key = None
        for _, future in self._waiters:
            if not future.done():
                future.set_exception(NotConnectedError("disconnected while waiting for a response"))
        if was_connected:
            _LOGGER.debug("%s: disconnected", self.address)
            self._fire_connection(False)

    def _fire_connection(self, connected: bool) -> None:
        for callback in list(self._connection_callbacks):
            try:
                callback(connected)
            except Exception:
                _LOGGER.exception("connection callback failed")

    # --- Sending ----------------------------------------------------------------------------------

    async def send(self, command: p.Command, address: int = ADDRESS_BROADCAST, *, response: bool = True) -> None:
        """Send ``command`` to ``address`` (a lamp, a group address, or broadcast)."""
        client, key = self._client, self._session_key
        if client is None or key is None or not client.is_connected:
            raise NotConnectedError("not connected; call connect() first")
        async with self._write_lock:
            plain = build_command(self._sequence.next(), address, command.opcode, command.params)
            packet = encrypt_command(key, self._mac_bytes, plain)
            _LOGGER.debug("%s: send %s -> %s", self.address, plain.hex(), packet.hex())
            await client.write_gatt_char(CHAR_COMMAND_UUID, packet, response=response)

    async def request(
        self,
        command: p.Command,
        address: int,
        match: Callable[[p.Event], bool],
        timeout: float = DEFAULT_RESPONSE_TIMEOUT,
    ) -> p.Event:
        """Send ``command`` and wait for the first event for which ``match(event)`` is true."""
        future: asyncio.Future[p.Event] = asyncio.get_running_loop().create_future()
        waiter = (match, future)
        self._waiters.append(waiter)
        try:
            await self.send(command, address)
            return await asyncio.wait_for(future, timeout)
        except TimeoutError as err:
            raise ResponseTimeoutError(f"no answer from 0x{address:04X} within {timeout}s") from err
        finally:
            self._waiters.remove(waiter)

    async def collect(
        self,
        command: p.Command | None,
        match: Callable[[p.Event], bool],
        duration: float,
        address: int = ADDRESS_BROADCAST,
    ) -> list[p.Event]:
        """Send ``command`` (if any) and gather matching events for ``duration`` seconds."""
        bucket: list[p.Event] = []
        collector = (match, bucket)
        self._collectors.append(collector)
        try:
            if command is not None:
                await self.send(command, address)
            await asyncio.sleep(duration)
        finally:
            self._collectors.remove(collector)
        return bucket

    async def _request_typed(self, command: p.Command, address: int, kind: type[_T], timeout: float) -> _T:
        event = await self.request(
            command,
            address,
            lambda e: isinstance(e, kind) and getattr(e, "address", None) == address,
            timeout,
        )
        assert isinstance(event, kind)
        return event

    # --- Receiving --------------------------------------------------------------------------------

    def _on_notification(self, _sender: Any, data: bytearray) -> None:
        key = self._session_key
        if key is None:
            return
        plain = decrypt_notification(key, self._mac_bytes, bytes(data))
        if plain is None:
            _LOGGER.debug("%s: dropping notification with bad MIC: %s", self.address, bytes(data).hex())
            return
        notification = p.Notification.from_plaintext(plain)
        if notification is None:
            _LOGGER.debug("%s: ignoring non-mesh notification: %s", self.address, plain.hex())
            return
        _LOGGER.debug("%s: recv %s", self.address, plain.hex())
        try:
            events = p.decode_notification(notification)
        except Exception as err:  # malformed packet from a lamp
            _LOGGER.debug("%s: could not decode %s: %s", self.address, plain.hex(), err)
            events = [p.UnknownNotification(notification)]
        for event in events:
            self._handle_event(event)

    def handle_event(self, event: p.Event) -> None:
        """Feed an event in as if it had been received (useful for tests and gateways)."""
        self._handle_event(event)

    def _handle_event(self, event: p.Event) -> None:
        changed = self._apply_event(event)
        for match, future in list(self._waiters):
            if not future.done() and match(event):
                future.set_result(event)
        for match, bucket in self._collectors:
            if match(event):
                bucket.append(event)
        for callback in list(self._event_callbacks):
            try:
                callback(event)
            except Exception:
                _LOGGER.exception("event callback failed")
        if changed is not None:
            listeners = [*self._light_callbacks.get(changed.address, []), *self._light_callbacks.get(None, [])]
            for listener in listeners:
                try:
                    listener(changed)
                except Exception:
                    _LOGGER.exception("light callback failed")

    def _light(self, address: int) -> Light:
        light = self._lights.get(address)
        if light is None:
            light = self._lights[address] = Light(address=address, state=LightState(address=address))
        return light

    def _apply_event(self, event: p.Event) -> Light | None:
        if isinstance(event, p.StatusReport):
            if event.mac_hint and any(event.mac_hint):
                self._mac_hints[event.address] = event.mac_hint
            light = self._light(event.address)
            event.apply_to(light.state)
            return light
        if isinstance(event, DeviceDetails):
            light = self._light(event.address)
            light.details = event
            return light
        if isinstance(event, p.NameReport):
            light = self._light(event.address)
            light.name = event.name
            return light
        if isinstance(event, p.GroupReport):
            light = self._light(event.address)
            light.groups = event.groups
            return light
        if isinstance(event, p.SceneReport):
            light = self._light(event.address)
            light.scenes = event.scenes
            return light
        if isinstance(event, p.PowerOnMemoryReport):
            light = self._light(event.address)
            light.power_on_memory = event.enabled
            return light
        return None

    async def wait_for_lights(self, count: int | None = None, timeout: float = 3.0) -> dict[int, Light]:
        """Wait for status reports: until ``count`` lamps are known, or for ``timeout`` seconds."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if count is not None and len(self._lights) >= count:
                break
            await asyncio.sleep(0.1)
        return self.lights

    def _targets(self, address: int) -> list[Light]:
        """Known lamps targeted by ``address`` (one lamp, a group, or broadcast)."""
        if address == ADDRESS_BROADCAST:
            return list(self._lights.values())
        if address >= GROUP_ADDRESS_BASE:
            group = address - GROUP_ADDRESS_BASE
            return [light for light in self._lights.values() if light.groups and group in light.groups]
        light = self._lights.get(address)
        return [light] if light is not None else []

    def _remember_color(
        self,
        address: int,
        hue: int,
        saturation: int,
        *,
        brightness: int | None = None,
        is_on: bool | None = None,
    ) -> None:
        """Keep cached hue/saturation in sync after sending color, since 0xDC reports omit them."""
        for light in self._targets(address):
            light.state.data_type = DataType.COLOR
            light.state.hue = hue
            light.state.saturation = saturation
            if brightness is not None:
                light.state.brightness = brightness
            if is_on is not None:
                light.state.is_on = is_on

    # --- Light control ----------------------------------------------------------------------------

    async def turn_on(
        self,
        address: int = ADDRESS_BROADCAST,
        *,
        brightness: int | None = None,
        rgb: tuple[int, int, int] | None = None,
        hs: tuple[float, float] | None = None,
        color_temp: int | None = None,
    ) -> None:
        """Turn on, optionally setting brightness (0-255) and one of ``rgb``, ``hs`` or ``color_temp``.

        ``hs`` is HSV hue in degrees and saturation in percent; ``color_temp`` is 0-255.
        """
        if sum(x is not None for x in (rgb, hs, color_temp)) > 1:
            raise ValueError("give at most one of rgb, hs and color_temp")
        if rgb is not None or hs is not None:
            if rgb is not None:
                hue, sat = rgb_to_hs_bytes(*rgb)
                rgb_bytes = rgb
            else:
                assert hs is not None
                hue, sat = hs_to_bytes(*hs)
                rgb_bytes = hs_to_rgb(*hs)
            if brightness is not None:
                await self.send(p.set_hs_brightness_and_power(hue, sat, brightness, True), address)
            else:
                await self.send(p.set_hs_and_power(hue, sat, rgb_bytes, True), address)
            self._remember_color(address, hue, sat, brightness=brightness, is_on=True)
        elif color_temp is not None:
            await self.send(p.set_color_temp_and_power(color_temp, True), address)
            if brightness is not None:
                await self.send(p.set_brightness(brightness), address)
        elif brightness is not None:
            await self.send(p.set_brightness_and_power(brightness, True), address)
        else:
            await self.send(p.set_power(True), address)

    async def turn_off(self, address: int = ADDRESS_BROADCAST, *, delay: int | None = None) -> None:
        """Turn off now, or after ``delay`` seconds."""
        await self.send(p.turn_off_after(delay) if delay else p.set_power(False), address)

    async def set_brightness(self, level: int, address: int = ADDRESS_BROADCAST) -> None:
        """Set brightness 0-255 without changing on/off."""
        await self.send(p.set_brightness(level), address)

    async def set_rgb(self, red: int, green: int, blue: int, address: int = ADDRESS_BROADCAST) -> None:
        """Set color from RGB (converted like the app does)."""
        hue, sat = rgb_to_hs_bytes(red, green, blue)
        await self.send(p.set_hs(hue, sat), address)
        self._remember_color(address, hue, sat)

    async def set_hs(self, hue: float, saturation: float, address: int = ADDRESS_BROADCAST) -> None:
        """Set color from HSV hue (degrees) and saturation (percent)."""
        hue_byte, sat_byte = hs_to_bytes(hue, saturation)
        await self.send(p.set_hs(hue_byte, sat_byte), address)
        self._remember_color(address, hue_byte, sat_byte)

    async def set_color_temp(self, color_temp: int, address: int = ADDRESS_BROADCAST) -> None:
        """Set color temperature 0-255 (and turn on, as the app does)."""
        await self.send(p.set_color_temp_and_power(color_temp, True), address)

    async def set_effect(
        self,
        effect: Effect | int,
        address: int = ADDRESS_BROADCAST,
        *,
        speed: float | None = None,
        switch_time: int | None = None,
        fade: int = 0,
    ) -> None:
        """Start a built-in effect. ``speed`` is 0-100 like the app; or give ``switch_time``."""
        if speed is not None and switch_time is not None:
            raise ValueError("give speed or switch_time, not both")
        if switch_time is None:
            switch_time = effect_speed_to_switch_time(50 if speed is None else speed)
        await self.send(p.set_effect(effect, switch_time, fade), address)

    async def stop_effect(self, address: int = ADDRESS_BROADCAST) -> None:
        await self.send(p.stop_effect(), address)

    # --- Scenes, groups, settings -----------------------------------------------------------------

    async def call_scene(self, scene: int, address: int = ADDRESS_BROADCAST) -> None:
        await self.send(p.call_scene(scene), address)

    async def store_scene(self, scene: int, addresses: Iterable[int] | None = None) -> None:
        """Save each lamp's current state as ``scene`` (all known lamps if ``addresses`` is None)."""
        for address in list(addresses) if addresses is not None else list(self._lights):
            light = self._lights.get(address)
            if light is None or light.state.data_type is None:
                raise ProtocolError(f"no state known for lamp 0x{address:02X}; wait for a status report")
            await self.send(p.store_scene(scene, light.state), address)

    async def delete_scene(self, scene: int, address: int = ADDRESS_BROADCAST) -> None:
        await self.send(p.delete_scene(scene), address)

    async def add_to_group(self, group: int, address: int) -> None:
        await self.send(p.set_group_membership(group, True), address)

    async def remove_from_group(self, group: int, address: int) -> None:
        await self.send(p.set_group_membership(group, False), address)

    async def set_name(self, name: str, address: int) -> None:
        await self.send(p.set_name(name), address)

    async def set_power_on_memory(self, enabled: bool, address: int = ADDRESS_BROADCAST) -> None:
        await self.send(p.set_power_on_memory(enabled), address)

    async def sync_time(self, address: int = ADDRESS_BROADCAST, when: datetime | None = None) -> None:
        """Set the lamps' clock (to now by default); the app does this on connect."""
        await self.send(p.set_time(MeshTime.from_datetime(when or datetime.now())), address)

    async def reset(self, address: int) -> None:
        """Remove a lamp from this mesh; it goes back to the default mesh."""
        if address == ADDRESS_BROADCAST:
            raise ValueError("refusing to reset every lamp at once; give one address")
        await self.send(p.kick_out(), address)

    # --- Queries ----------------------------------------------------------------------------------

    async def refresh(self, address: int = ADDRESS_BROADCAST) -> None:
        """Ask lamps to report their current state; answers arrive as events."""
        await self.send(p.get_device_info(), address)

    async def get_details(self, address: int, timeout: float = DEFAULT_RESPONSE_TIMEOUT) -> DeviceDetails:
        """Device type, firmware version and MAC of one lamp."""
        return await self._request_typed(
            p.get_device_details(self._mac_hints.get(address, b"")),
            address,
            DeviceDetails,
            timeout,
        )

    async def get_name(self, address: int, timeout: float = DEFAULT_RESPONSE_TIMEOUT) -> str:
        return (await self._request_typed(p.get_name(), address, p.NameReport, timeout)).name

    async def get_groups(self, address: int, timeout: float = DEFAULT_RESPONSE_TIMEOUT) -> tuple[int, ...]:
        return (await self._request_typed(p.get_groups(), address, p.GroupReport, timeout)).groups

    async def get_scenes(self, address: int, timeout: float = DEFAULT_RESPONSE_TIMEOUT) -> tuple[int, ...]:
        return (await self._request_typed(p.get_scenes(), address, p.SceneReport, timeout)).scenes

    async def get_time(self, address: int, timeout: float = DEFAULT_RESPONSE_TIMEOUT) -> MeshTime:
        return (await self._request_typed(p.get_time(), address, p.TimeReport, timeout)).time

    async def get_power_on_memory(self, address: int, timeout: float = DEFAULT_RESPONSE_TIMEOUT) -> bool:
        report = await self._request_typed(p.get_power_on_memory(), address, p.PowerOnMemoryReport, timeout)
        return report.enabled
