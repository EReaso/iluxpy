"""Protocol constants for iLUX Mesh lights.

Values come from the iLUX Mesh Android app (``com.aifen.mesh.ble`` 8.0.4), mostly
``com.aifen.ble.lib.mesh.MeshCode`` / ``MeshUuid`` and ``com.aifen.mesh.ble.bean.MeshDeviceType``.
See ``docs/PROTOCOL.md`` for how they fit together.
"""

from __future__ import annotations

from enum import IntEnum

# --- GATT -----------------------------------------------------------------------------------------

SERVICE_UUID = "00010203-0405-0607-0809-0a0b0c0d1910"
"""Telink SmartLight service."""
CHAR_NOTIFY_UUID = "00010203-0405-0607-0809-0a0b0c0d1911"
CHAR_COMMAND_UUID = "00010203-0405-0607-0809-0a0b0c0d1912"
CHAR_OTA_UUID = "00010203-0405-0607-0809-0a0b0c0d1913"
CHAR_PAIR_UUID = "00010203-0405-0607-0809-0a0b0c0d1914"
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"

DEVICE_INFORMATION_SERVICE_UUID = "0000180a-0000-1000-8000-00805f9b34fb"
CHAR_FIRMWARE_REVISION_UUID = "00002a26-0000-1000-8000-00805f9b34fb"
CHAR_HARDWARE_REVISION_UUID = "00002a27-0000-1000-8000-00805f9b34fb"
CHAR_MODEL_NUMBER_UUID = "00002a24-0000-1000-8000-00805f9b34fb"
CHAR_MANUFACTURER_NAME_UUID = "00002a29-0000-1000-8000-00805f9b34fb"

# --- Mesh -----------------------------------------------------------------------------------------

VENDOR_ID = 0x0211
"""Telink's Bluetooth company ID, sent little-endian (``11 02``) in adverts and packets."""
VENDOR_ID_BYTES = b"\x11\x02"

DEFAULT_MESH_NAME = "LEMesh"
"""Mesh that new and factory-reset lamps join (``MeshParameters.MESH_NAME``)."""
DEFAULT_MESH_PASSWORD = "5188"
"""Password of :data:`DEFAULT_MESH_NAME` (``MeshParameters.MESH_PASSWORD``)."""

MAX_CREDENTIAL_LENGTH = 16
"""Mesh names and passwords are zero-padded to 16 bytes for login."""
MAX_PROVISION_CREDENTIALS_LENGTH = 10
"""``name + password`` must fit in one 10-byte command parameter block when moving a lamp."""

ADDRESS_BROADCAST = 0xFFFF
"""Destination address meaning "every lamp in the mesh"."""
ADDRESS_LOCAL = 0x0000
"""Destination address meaning "the lamp I am connected to"."""
GROUP_ADDRESS_BASE = 0x8000
"""Group *n* is addressed as ``0x8000 + n``."""
MAX_GROUPS_PER_DEVICE = 8

TRANSMIT_COUNT = 0x10
"""First parameter byte of most "get" requests (``MeshCode.TRANSMIT_COUNT``)."""

PAIR_OPCODE_REQUEST = 0x0C
PAIR_OPCODE_RESPONSE = 0x0D
PAIR_OPCODE_FAILED = 0x0E

LEVEL_MIN = 0
LEVEL_MAX = 255
CCT_MIN = 0
CCT_MAX = 255


class Opcode(IntEnum):
    """Mesh command opcodes (byte 7 of a command packet)."""

    BROADCAST_FIND = 0x01
    CHECK_KEY_SET = 0xCC
    SCENE_GET = 0xC0
    SCENE_INFO = 0xC1
    SCENE_GET2 = 0xC2
    LEVEL_SET = 0xD2
    GROUP_INFO = 0xD4
    GROUP_SET = 0xD7
    TIME_SET = 0xD8
    ALARM_SET = 0xD9
    DEVICE_INFO_GET = 0xDA
    DEVICE_STATE = 0xDB
    ONLINE_STATUS = 0xDC
    GROUP_GET = 0xDD
    COLOR_TEMPERATURE_UP = 0xDE
    COLOR_TEMPERATURE_DOWN = 0xDF
    DEVICE_ADDRESS_SET = 0xE0
    DEVICE_ADDRESS_INFO = 0xE1
    COLOR_SET = 0xE2
    KICK_OUT = 0xE3
    ALARM_ALTER = 0xE5
    ALARM_GET = 0xE6
    ALARM_INFO = 0xE7
    TIME_GET = 0xE8
    TIME_INFO = 0xE9
    QUERY = 0xEA
    """Generic "get" whose second parameter selects what to read (see :class:`QueryType`)."""
    QUERY_RESPONSE = 0xEB
    COLOR_TEMPERATURE_SET = 0xED
    SCENE_EDIT = 0xEE
    SCENE_CALL = 0xEF
    DEVICE_NAME_SET = 0xF0
    POWER_ON_MEMORY_SET = 0xF2
    """Also used for "jump mode" in the app (``OP_JUMP_MODE_SET``)."""
    STATE_SET = 0xF3
    """Change light state; first parameter is a :class:`StateCommand`."""
    TASK_DELETE = 0xFB
    TASK_GET = 0xFC
    TASK_CALL = 0xFD
    TASK_ADD = 0xFA
    TYPE_UPDATE = 0xF6
    ONE_KEY_SET = 0xF7
    CLOSE_DELAY_SET = 0xF8
    CLOSE_DELAY_GET = 0xF9
    MESH_CREDENTIALS_SET = 0xFE
    """Move a lamp into another mesh (``OP_NETNAME_ALTER`` / ``setPDK``)."""
    PASSWORD_ALTER = 0xFF


class StateCommand(IntEnum):
    """First parameter of :attr:`Opcode.STATE_SET` (``MeshCode.MESH_CHANGE_*``)."""

    SWITCH = 1
    LEVEL = 2
    LEVEL_AND_SWITCH = 3
    COLOR = 4
    COLOR_AND_SWITCH = 5
    COLOR_AND_LEVEL = 6
    MUSIC_MODE = 7
    SWITCH_AND_CCT = 9
    MODE = 11
    MODE_CLOSE = 12
    SHORT_CLICK = 14
    CLOSE_DELAY = 15
    CCT_LEVEL = 20
    CCT = 21
    BELT = 22


class QueryType(IntEnum):
    """Second parameter of :attr:`Opcode.QUERY`, echoed as the first byte of the response."""

    CHECK_VALUE = 0xCC
    DEVICE_NAME = 0xF0
    DEVICE_DETAIL = 0xF1
    POWER_ON_MEMORY = 0xF2
    ONE_KEY = 0xF7
    HEARTBEAT = 0xF8


class DataType(IntEnum):
    """Which kind of state a lamp is reporting (what it is doing, not what it can do)."""

    SWITCH = 1
    LEVEL = 2
    COLOR = 3
    CCT = 4
    DYNAMIC = 5


class DeviceType(IntEnum):
    """Main device type reported in device details (``MeshDeviceType``)."""

    LIGHT_SWITCH = 1
    LIGHT_DIMMABLE = 2
    LIGHT_CCT = 3
    LIGHT_RGB = 4
    LIGHT_RGBW = 5
    LIGHT_RGBWC = 6
    LIGHT_BUNCH = 8
    LIGHT_BELT = 9
    LIGHT_POWER_LI = 10
    ONE_KEY = 17
    SWITCH_DIMMABLE = 18
    SWITCH_DIMMABLE_COLOR = 19
    SENSOR_MOTION = 20
    SENSOR_LIGHT = 21
    SENSOR_MOTION_AND_LIGHT = 22
    SWITCH_TIMER = 23
    GATEWAY = 32


class SecondaryType(IntEnum):
    """Secondary device type for lights (fixture shape)."""

    DEFAULT = 0
    BULB = 1
    CEILING = 2
    STRIP = 3
    FLOOD = 4
    AMBIENT = 5
    DOWN_LIGHT = 6
    STAGE_LIGHT = 7
    PANEL_LIGHT = 8
    LAWN_LIGHT = 9


LIGHT_TYPES = frozenset(
    {
        DeviceType.LIGHT_DIMMABLE,
        DeviceType.LIGHT_CCT,
        DeviceType.LIGHT_RGB,
        DeviceType.LIGHT_RGBW,
        DeviceType.LIGHT_RGBWC,
        DeviceType.LIGHT_BUNCH,
        DeviceType.LIGHT_BELT,
        DeviceType.LIGHT_POWER_LI,
    }
)
"""Device types the app treats as lights (``MeshDevice.isLight``)."""


class Effect(IntEnum):
    """Built-in dynamic modes (``IDynamicMode``) with the names the app shows."""

    SINGLE_COLOR = 1
    THREE_COLORS = 2
    SEVEN_COLORS = 3
    RANDOM_COLORS = 4
    KFR = 5
    BUNCH_JUMP = 17
    BUNCH_SMOOTH = 18
    BUNCH_RANDOM = 19
    BUNCH_FIREWORKS = 20
    STRIP_SEQUENTIAL = 33
    STRIP_ALTERNATE = 34
    STRIP_MULTI_COLOR = 35
    STRIP_METEOR = 36
    STRIP_SMOOTH = 37
    STRIP_JUMP = 38
    STRIP_STACKING = 39
    STRIP_RANDOM = 40


EFFECT_NAMES: dict[Effect, str] = {
    Effect.SINGLE_COLOR: "Single color",
    Effect.THREE_COLORS: "3 colors",
    Effect.SEVEN_COLORS: "7 colors",
    Effect.RANDOM_COLORS: "Random colors",
    Effect.KFR: "KFR",
    Effect.BUNCH_JUMP: "Jump",
    Effect.BUNCH_SMOOTH: "Smooth",
    Effect.BUNCH_RANDOM: "Random",
    Effect.BUNCH_FIREWORKS: "Fireworks",
    Effect.STRIP_SEQUENTIAL: "Sequential",
    Effect.STRIP_ALTERNATE: "Alternate",
    Effect.STRIP_MULTI_COLOR: "Multi-color",
    Effect.STRIP_METEOR: "Meteor",
    Effect.STRIP_SMOOTH: "Smooth",
    Effect.STRIP_JUMP: "Jump",
    Effect.STRIP_STACKING: "Stacking",
    Effect.STRIP_RANDOM: "Random",
}

LIGHT_EFFECTS = (Effect.SINGLE_COLOR, Effect.THREE_COLORS, Effect.SEVEN_COLORS, Effect.RANDOM_COLORS)
"""Effects the app offers for ordinary color lights."""
BUNCH_EFFECTS = (Effect.BUNCH_SMOOTH, Effect.BUNCH_JUMP, Effect.BUNCH_RANDOM, Effect.BUNCH_FIREWORKS)
"""Effects the app offers for string ("bunch") lights."""

EFFECT_SWITCH_TIME_MIN = 81
"""Fastest effect step time the app's speed slider produces (``(10 - 7) ** 4``)."""
EFFECT_SWITCH_TIME_MAX = 10000
"""Slowest effect step time the app's speed slider produces (``10 ** 4``)."""
