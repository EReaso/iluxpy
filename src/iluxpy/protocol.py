"""Mesh commands and notifications (plaintext layer).

Builders return a :class:`Command` (opcode + up to 10 parameter bytes). The destination
address and encryption are added by :class:`iluxpy.IluxMesh`. Every builder mirrors a method of
the app's ``MeshController``, named in its docstring.

Decrypted notifications are turned into typed events by :func:`decode_notification`.
"""

from __future__ import annotations

from dataclasses import dataclass

from .color import rgb_to_hs_bytes
from .const import (
    CCT_MAX,
    CCT_MIN,
    GROUP_ADDRESS_BASE,
    LEVEL_MAX,
    LEVEL_MIN,
    MAX_GROUPS_PER_DEVICE,
    MAX_PROVISION_CREDENTIALS_LENGTH,
    TRANSMIT_COUNT,
    VENDOR_ID_BYTES,
    DataType,
    DeviceType,
    Effect,
    Opcode,
    QueryType,
    SecondaryType,
    StateCommand,
)
from .crypto import COMMAND_PARAMS_LENGTH, PACKET_LENGTH
from .exceptions import InvalidCredentialsError
from .models import DeviceDetails, LightState, MeshTime, enum_or_int

DEVICE_NAME_LENGTH = 9
SCENE_INDEX_MARKER = 0xAA


@dataclass(frozen=True, slots=True)
class Command:
    """An opcode and its parameters, ready to be addressed and encrypted."""

    opcode: int
    params: bytes = b""

    def __post_init__(self) -> None:
        if not 0 <= self.opcode <= 0xFF:
            raise ValueError("opcode must be one byte")
        if len(self.params) > COMMAND_PARAMS_LENGTH:
            raise ValueError(f"at most {COMMAND_PARAMS_LENGTH} parameter bytes")


def _byte(name: str, value: int, low: int = 0, high: int = 255) -> int:
    if not low <= value <= high:
        raise ValueError(f"{name} must be {low}-{high}, got {value}")
    return value


def _u16(value: int) -> bytes:
    if not 0 <= value <= 0xFFFF:
        raise ValueError(f"{value} does not fit in 16 bits")
    return value.to_bytes(2, "little")


def _state(*params: int) -> Command:
    return Command(Opcode.STATE_SET, bytes(params))


def group_address(group: int) -> int:
    """Mesh address of group number ``group`` (0-254)."""
    return GROUP_ADDRESS_BASE + _byte("group", group, 0, 254)


# --- Light state (Opcode.STATE_SET) ---------------------------------------------------------------


def set_power(on: bool) -> Command:
    """Turn on or off (``callSwitch``)."""
    return _state(StateCommand.SWITCH, int(on))


def turn_off_after(seconds: int) -> Command:
    """Turn off after a delay in seconds (``callSwitchAndDelay``)."""
    return Command(Opcode.STATE_SET, bytes([StateCommand.SWITCH, 0]) + _u16(seconds))


def set_brightness(level: int) -> Command:
    """Set brightness 0-255 without changing on/off (``callLevel``)."""
    return _state(StateCommand.LEVEL, _byte("level", level, LEVEL_MIN, LEVEL_MAX))


def set_brightness_and_power(level: int, on: bool = True) -> Command:
    """Set brightness and on/off together (``callSwitchAndLevel``)."""
    return _state(StateCommand.LEVEL_AND_SWITCH, _byte("level", level, LEVEL_MIN, LEVEL_MAX), int(on))


def set_hs(hue: int, saturation: int) -> Command:
    """Set color from hue/saturation bytes (``callColor``)."""
    return _state(StateCommand.COLOR, _byte("hue", hue), _byte("saturation", saturation))


def set_rgb(red: int, green: int, blue: int) -> Command:
    """Set color from RGB, converted exactly as the app does (``callColor``)."""
    return set_hs(*rgb_to_hs_bytes(red, green, blue))


def set_rgb_and_power(red: int, green: int, blue: int, on: bool = True) -> Command:
    """Set color and on/off (``callSwitchAndColor``); also carries the raw RGB."""
    return set_hs_and_power(*rgb_to_hs_bytes(red, green, blue), (red, green, blue), on)


def set_hs_and_power(hue: int, saturation: int, rgb: tuple[int, int, int], on: bool = True) -> Command:
    """Like :func:`set_rgb_and_power` but with explicit hue/saturation bytes."""
    red, green, blue = (_byte("rgb", c) for c in rgb)
    return _state(
        StateCommand.COLOR_AND_SWITCH,
        _byte("hue", hue),
        _byte("saturation", saturation),
        int(on),
        red,
        green,
        blue,
    )


def set_hs_brightness_and_power(hue: int, saturation: int, level: int, on: bool = True) -> Command:
    """Set color, brightness and on/off in one go (``callColorAndLevelAndSwitch``)."""
    return _state(
        StateCommand.COLOR_AND_LEVEL,
        _byte("hue", hue),
        _byte("saturation", saturation),
        _byte("level", level, LEVEL_MIN, LEVEL_MAX),
        int(on),
    )


def set_color_temp_and_power(color_temp: int, on: bool = True) -> Command:
    """Set color temperature 0-255 and on/off (``callSwitchAndCct``)."""
    return _state(StateCommand.SWITCH_AND_CCT, _byte("color_temp", color_temp, CCT_MIN, CCT_MAX), int(on))


def set_effect(effect: Effect | int, switch_time: int = 1000, fade: int = 0) -> Command:
    """Start a built-in dynamic mode (``callMode``).

    ``switch_time`` is the step time; the app's speed slider sends 81 (fast) to 10000 (slow).
    ``fade`` is the transition byte; the app sends 0 or 255 depending on a toggle.
    """
    return Command(
        Opcode.STATE_SET,
        bytes([StateCommand.MODE, _byte("effect", int(effect))]) + _u16(switch_time) + bytes([_byte("fade", fade)]),
    )


def stop_effect() -> Command:
    """Stop the running dynamic mode (``stopMode``)."""
    return _state(StateCommand.MODE_CLOSE, 0)


def set_strip_effect(effect: Effect | int, speed: int, color_mode: int, point: int) -> Command:
    """Start a light-strip ("belt") mode (``callBelt``); parameters are passed through raw."""
    return _state(
        StateCommand.BELT,
        _byte("effect", int(effect)),
        _byte("speed", speed),
        _byte("color_mode", color_mode),
        _byte("point", point),
    )


def set_music_mode(hue: int, saturation: int, level: int, on: bool, extra: int) -> Command:
    """Music mode frame (``callMusicMode``); parameters are passed through raw."""
    return _state(
        StateCommand.MUSIC_MODE,
        _byte("hue", hue),
        _byte("saturation", saturation),
        level & 0xFF,
        int(on),
        _byte("extra", extra),
    )


def short_click() -> Command:
    """``shortClick`` (toggle-like action used by the app's widgets)."""
    return _state(StateCommand.SHORT_CLICK)


def start_close_delay() -> Command:
    """Start the configured close delay (``closeDelay``)."""
    return _state(StateCommand.CLOSE_DELAY)


def set_close_delay(seconds: int) -> Command:
    """Configure the close delay (``setCloseDelay``)."""
    return Command(Opcode.CLOSE_DELAY_SET, _u16(seconds))


# --- Queries --------------------------------------------------------------------------------------


def query(query_type: QueryType | int, extra: bytes = b"") -> Command:
    """Generic query; the answer arrives as :attr:`Opcode.QUERY_RESPONSE`."""
    return Command(Opcode.QUERY, bytes([TRANSMIT_COUNT, int(query_type)]) + extra)


def get_device_details(mac_prefix: bytes = b"") -> Command:
    """Ask for type, firmware version and MAC (``getStatus``); also triggers a state report."""
    return query(QueryType.DEVICE_DETAIL, mac_prefix)


def get_name() -> Command:
    """Ask for the lamp's name (``getDeviceName``)."""
    return query(QueryType.DEVICE_NAME)


def get_power_on_memory() -> Command:
    """Ask whether the lamp restores its state after power loss (``getPowerMemory``)."""
    return query(QueryType.POWER_ON_MEMORY)


def get_device_info() -> Command:
    """``getDeviceInfo``."""
    return Command(Opcode.DEVICE_INFO_GET, bytes([TRANSMIT_COUNT]))


def find_devices() -> Command:
    """Ask every lamp to report itself (``broadFoundDevice``)."""
    return Command(Opcode.BROADCAST_FIND)


# --- Settings -------------------------------------------------------------------------------------


def set_name(name: str) -> Command:
    """Rename a lamp; at most 9 bytes of UTF-8 (``modifyDeviceName``)."""
    raw = name.encode()
    if not raw or len(raw) > DEVICE_NAME_LENGTH:
        raise ValueError(f"name must be 1-{DEVICE_NAME_LENGTH} bytes of UTF-8")
    return Command(Opcode.DEVICE_NAME_SET, raw.ljust(DEVICE_NAME_LENGTH, b"\0"))


def set_power_on_memory(enabled: bool) -> Command:
    """Restore the last state after power loss, or not (``switchPowerMemory``)."""
    return Command(Opcode.POWER_ON_MEMORY_SET, bytes([0 if enabled else 1]))


def set_time(value: MeshTime) -> Command:
    """Set the lamp's clock (``setTime``); used by timers and alarms."""
    return Command(Opcode.TIME_SET, value.to_params())


def get_time() -> Command:
    return Command(Opcode.TIME_GET, bytes([TRANSMIT_COUNT]))


# --- Groups and scenes ----------------------------------------------------------------------------


def set_group_membership(group: int, member: bool) -> Command:
    """Add the lamp to group ``group`` (0-254), or remove it (``updateGroup``)."""
    return Command(Opcode.GROUP_SET, bytes([int(member)]) + _u16(group_address(group)))


def get_groups() -> Command:
    """Ask which groups a lamp belongs to (``getGroup``)."""
    return Command(Opcode.GROUP_GET, bytes([TRANSMIT_COUNT, 1]))


def store_scene(scene: int, state: LightState) -> Command:
    """Store ``state`` as scene ``scene`` on the addressed lamp (the app's "save scene").

    The app sends each lamp its own current state; the lamp replays it on :func:`call_scene`.
    """
    head = [1, _byte("scene", scene, 1, 255)]
    data_type = state.data_type
    on = int(bool(state.is_on))
    level = state.brightness or 0
    if data_type == DataType.SWITCH:
        body = [DataType.SWITCH, on]
    elif data_type == DataType.LEVEL:
        body = [DataType.LEVEL, on, level]
    elif data_type == DataType.COLOR:
        body = [DataType.COLOR, on, level, state.hue or 0, state.saturation or 0]
    elif data_type == DataType.CCT:
        body = [DataType.CCT, on, level, state.color_temp or 0]
    elif data_type == DataType.DYNAMIC:
        switch_time = state.effect_switch_time or 0
        body = [
            DataType.DYNAMIC,
            int(state.effect or 0),
            switch_time & 0xFF,
            (switch_time >> 8) & 0xFF,
            state.effect_fade or 0,
        ]
    else:
        raise ValueError("lamp state has no data type yet; wait for a status report")
    return Command(Opcode.SCENE_EDIT, bytes(head + body))


def delete_scene(scene: int) -> Command:
    """Remove scene ``scene`` from the addressed lamp (``delScene``)."""
    return Command(Opcode.SCENE_EDIT, bytes([0, _byte("scene", scene, 1, 255)]))


def call_scene(scene: int) -> Command:
    """Activate scene ``scene``; the app sends this to every lamp (``callScene``)."""
    return Command(Opcode.SCENE_CALL, bytes([_byte("scene", scene, 1, 255)]))


def get_scenes() -> Command:
    """Ask which scene IDs a lamp stores (``getSceneLocal``)."""
    return Command(Opcode.SCENE_GET, bytes([TRANSMIT_COUNT, 0xFF]))


# --- Provisioning ---------------------------------------------------------------------------------


def set_address(new_address: int, mac_bytes: bytes) -> Command:
    """Give the lamp with MAC ``mac_bytes`` a new mesh address (``alterDeviceAddr``).

    ``mac_bytes`` are the six bytes from :class:`DeviceDetails` ``.mac_bytes``.
    """
    if len(mac_bytes) != 6:
        raise ValueError("mac_bytes must be 6 bytes")
    return Command(Opcode.DEVICE_ADDRESS_SET, _u16(_byte("new_address", new_address, 1, 0xFE)) + mac_bytes)


def set_mesh_credentials(name: str, password: str) -> Command:
    """Move the lamp into mesh ``name`` / ``password`` (``setPDK``).

    Name and password together must fit in 10 bytes, which the app's ``DDHHMM`` + 4-digit
    scheme does exactly.
    """
    raw = name.encode() + password.encode()
    if not name or not password:
        raise InvalidCredentialsError("mesh name and password must not be empty")
    if len(raw) > MAX_PROVISION_CREDENTIALS_LENGTH:
        raise InvalidCredentialsError(f"mesh name + password must be at most {MAX_PROVISION_CREDENTIALS_LENGTH} bytes")
    return Command(Opcode.MESH_CREDENTIALS_SET, raw.ljust(MAX_PROVISION_CREDENTIALS_LENGTH, b"\0"))


def kick_out() -> Command:
    """Remove the lamp from the mesh; it returns to the default mesh (``kickOut``)."""
    return Command(Opcode.KICK_OUT, b"\x01")


# --- Notifications --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Notification:
    """A decrypted notification, split into its fields."""

    sequence: int
    source: int
    """Mesh address of the lamp that sent it (one byte, as the app reads it)."""
    opcode: int
    params: bytes

    @classmethod
    def from_plaintext(cls, plain: bytes) -> Notification | None:
        """Parse a decrypted 20-byte packet; ``None`` if it is not an iLUX mesh packet."""
        if len(plain) < PACKET_LENGTH or plain[8:10] != VENDOR_ID_BYTES:
            return None
        return cls(
            sequence=int.from_bytes(plain[0:3], "little"),
            source=plain[3],
            opcode=plain[7],
            params=bytes(plain[10:20]),
        )


@dataclass(frozen=True, slots=True)
class StatusReport:
    """State of one lamp (from :attr:`Opcode.ONLINE_STATUS` or :attr:`Opcode.DEVICE_STATE`)."""

    address: int
    online: bool
    data_type: DataType | int
    is_on: bool | None = None
    brightness: int | None = None
    hue: int | None = None
    saturation: int | None = None
    color_temp: int | None = None
    effect: Effect | int | None = None
    effect_switch_time: int | None = None
    effect_fade: int | None = None
    ttc: int | None = None
    hops: int | None = None
    mac_hint: bytes = b""
    """Bytes 7-9 of the report; the app passes them back to target one lamp during setup."""
    from_online_status: bool = False
    """True when decoded from :attr:`Opcode.ONLINE_STATUS` (0xDC), which omits real hue/sat."""

    def apply_to(self, state: LightState) -> None:
        """Merge this report into ``state``, like ``MeshDevice.refresh`` / ``AppMesh`` does.

        Real lamps send placeholder ``hue=0, saturation=255`` and a 3-byte MAC hint in
        ``0xDC`` (``ONLINE_STATUS``); only ``0xDB`` (``DEVICE_STATE``) carries authoritative
        hue, saturation, ``ttc`` and ``hops``.
        """
        state.online = self.online
        state.data_type = self.data_type
        if not self.from_online_status:
            state.ttc = self.ttc
            state.hops = self.hops
        if self.data_type == DataType.DYNAMIC:
            state.is_on = True
            state.effect = self.effect
            state.effect_switch_time = self.effect_switch_time
            state.effect_fade = self.effect_fade
            return
        if self.is_on is not None:
            state.is_on = self.is_on
        fields: tuple[str, ...] = (
            ("brightness", "color_temp")
            if self.from_online_status
            else ("brightness", "hue", "saturation", "color_temp")
        )
        for name in fields:
            value = getattr(self, name)
            if value is not None:
                setattr(state, name, value)


@dataclass(frozen=True, slots=True)
class NameReport:
    address: int
    name: str


@dataclass(frozen=True, slots=True)
class GroupReport:
    address: int
    groups: tuple[int, ...]
    """Group numbers (group ``n`` is addressed as ``0x8000 + n``)."""


@dataclass(frozen=True, slots=True)
class SceneReport:
    address: int
    scenes: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class PowerOnMemoryReport:
    address: int
    enabled: bool


@dataclass(frozen=True, slots=True)
class TimeReport:
    address: int
    time: MeshTime


@dataclass(frozen=True, slots=True)
class AddressChanged:
    address: int
    params: bytes


@dataclass(frozen=True, slots=True)
class UnknownNotification:
    """Anything iluxpy does not decode; ``notification`` holds the raw fields."""

    notification: Notification


Event = (
    StatusReport
    | DeviceDetails
    | NameReport
    | GroupReport
    | SceneReport
    | PowerOnMemoryReport
    | TimeReport
    | AddressChanged
    | UnknownNotification
)


def parse_status(
    address: int,
    params: bytes,
    *,
    include_mac_hint: bool = True,
    from_online_status: bool = False,
) -> StatusReport:
    """Decode the 10-byte state block shared by 0xDC and 0xDB (``MeshDevice(byte[])``)."""
    data_type = enum_or_int(DataType, params[2])
    is_on: bool | None = None
    brightness = hue = saturation = color_temp = None
    effect: Effect | int | None = None
    switch_time = fade = None
    if data_type in (DataType.SWITCH, DataType.LEVEL, DataType.COLOR, DataType.CCT):
        is_on = params[3] != 0
    if data_type in (DataType.LEVEL, DataType.COLOR, DataType.CCT):
        brightness = params[4]
    if data_type == DataType.COLOR:
        hue, saturation = params[5], params[6]
    elif data_type == DataType.CCT:
        color_temp = params[5]
    elif data_type == DataType.DYNAMIC:
        is_on = True
        effect = enum_or_int(Effect, params[3])
        switch_time = params[4] | (params[5] << 8)
        fade = params[6]
    return StatusReport(
        address=address,
        online=params[1] != 0,
        data_type=data_type,
        is_on=is_on,
        brightness=brightness,
        hue=hue,
        saturation=saturation,
        color_temp=color_temp,
        effect=effect,
        effect_switch_time=switch_time,
        effect_fade=fade,
        ttc=params[8],
        hops=params[9],
        mac_hint=bytes(params[7:10]) if include_mac_hint else b"",
        from_online_status=from_online_status,
    )


def parse_device_details(address: int, params: bytes) -> DeviceDetails:
    """Decode a device-detail answer (``MeshDevice(int, byte[])``)."""
    mac_bytes = bytes(params[4:10])
    return DeviceDetails(
        address=address,
        device_type=enum_or_int(DeviceType, params[1]),
        secondary_type=enum_or_int(SecondaryType, params[2]),
        firmware_version=params[3],
        mac=":".join(f"{b:02X}" for b in mac_bytes),
        mac_bytes=mac_bytes,
    )


def decode_notification(notification: Notification) -> list[Event]:
    """Turn a notification into zero or more events."""
    op, params, source = notification.opcode, notification.params, notification.source
    if op == Opcode.ONLINE_STATUS:
        # The app ignores entries whose bytes 7-9 are all zero.
        if params[7:10] == b"\0\0\0":
            return []
        return [parse_status(params[0], params, include_mac_hint=True, from_online_status=True)]
    if op == Opcode.DEVICE_STATE:
        return [parse_status(source, params, include_mac_hint=False, from_online_status=False)]
    if op == Opcode.GROUP_INFO:
        groups = tuple(b for b in params[:MAX_GROUPS_PER_DEVICE] if b != 0xFF)
        return [GroupReport(source, groups)]
    if op == Opcode.SCENE_INFO:
        if params[9] == SCENE_INDEX_MARKER:
            return [SceneReport(source, tuple(b for b in params[:8] if b != 0))]
        return [UnknownNotification(notification)]
    if op == Opcode.TIME_INFO:
        return [TimeReport(source, MeshTime.from_params(params))]
    if op == Opcode.DEVICE_ADDRESS_INFO:
        return [AddressChanged(source, params)]
    if op == Opcode.QUERY_RESPONSE:
        kind = params[0]
        if kind == QueryType.DEVICE_DETAIL:
            return [parse_device_details(source, params)]
        if kind == QueryType.DEVICE_NAME:
            name = params[1:].split(b"\0", 1)[0].decode("utf-8", errors="replace").strip()
            return [NameReport(source, name)]
        if kind == QueryType.POWER_ON_MEMORY and params[1] in (0, 1):
            return [PowerOnMemoryReport(source, params[1] == 0)]
    return [UnknownNotification(notification)]
