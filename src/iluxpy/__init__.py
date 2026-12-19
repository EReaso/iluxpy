"""Local Bluetooth control of iLUX Mesh lights (Lighting EVER / LE / Lepro)."""

from __future__ import annotations

from .const import (
    ADDRESS_BROADCAST,
    DEFAULT_MESH_NAME,
    DEFAULT_MESH_PASSWORD,
    DataType,
    DeviceType,
    Effect,
    SecondaryType,
)
from .credentials import derive_password, generate_mesh_credentials
from .discovery import IluxAdvertisement, discover, find_mesh_device, parse_advertisement
from .exceptions import (
    AuthenticationError,
    DeviceNotFoundError,
    IluxError,
    InvalidCredentialsError,
    NotConnectedError,
    ProtocolError,
    ResponseTimeoutError,
)
from .mesh import IluxMesh, effect_speed_to_switch_time, switch_time_to_effect_speed
from .models import DeviceDetails, Light, LightState, MeshTime
from .protocol import group_address

__version__ = "0.1.0"

__all__ = [
    "ADDRESS_BROADCAST",
    "DEFAULT_MESH_NAME",
    "DEFAULT_MESH_PASSWORD",
    "AuthenticationError",
    "DataType",
    "DeviceDetails",
    "DeviceNotFoundError",
    "DeviceType",
    "Effect",
    "IluxAdvertisement",
    "IluxError",
    "IluxMesh",
    "InvalidCredentialsError",
    "Light",
    "LightState",
    "MeshTime",
    "NotConnectedError",
    "ProtocolError",
    "ResponseTimeoutError",
    "SecondaryType",
    "__version__",
    "derive_password",
    "discover",
    "effect_speed_to_switch_time",
    "find_mesh_device",
    "generate_mesh_credentials",
    "group_address",
    "parse_advertisement",
    "switch_time_to_effect_speed",
]
