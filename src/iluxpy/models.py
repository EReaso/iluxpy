"""Data classes for lamp state and information."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum
from typing import TypeVar

from .color import bytes_to_hs, hs_bytes_to_rgb
from .const import LIGHT_TYPES, DataType, DeviceType, Effect, SecondaryType

_E = TypeVar("_E", bound=IntEnum)


def enum_or_int(enum: type[_E], value: int) -> _E | int:
    """Return ``enum(value)``, or the plain int for values the app does not know about."""
    try:
        return enum(value)
    except ValueError:
        return value


@dataclass(slots=True)
class LightState:
    """Last known state of one lamp, merged from status notifications.

    ``data_type`` says which mode the lamp is in (on/off only, brightness, color, color
    temperature or a dynamic effect). Fields that belong to other modes keep their last value.
    """

    address: int
    online: bool = False
    is_on: bool | None = None
    data_type: DataType | int | None = None
    brightness: int | None = None
    """0-255."""
    hue: int | None = None
    """0-255 (device units); see :attr:`hs_color`."""
    saturation: int | None = None
    """0-255 (device units); see :attr:`hs_color`."""
    color_temp: int | None = None
    """0-100, as the app's slider."""
    effect: Effect | int | None = None
    effect_switch_time: int | None = None
    effect_fade: int | None = None
    ttc: int | None = None
    hops: int | None = None

    @property
    def hs_color(self) -> tuple[float, float] | None:
        """Hue in degrees and saturation in percent, if a color is known."""
        if self.hue is None or self.saturation is None:
            return None
        return bytes_to_hs(self.hue, self.saturation)

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Approximate RGB at full color, if a color is known."""
        if self.hue is None or self.saturation is None:
            return None
        return hs_bytes_to_rgb(self.hue, self.saturation)

    @property
    def effect_active(self) -> bool:
        return self.data_type == DataType.DYNAMIC


@dataclass(slots=True, frozen=True)
class DeviceDetails:
    """Answer to a device-detail query (``QueryType.DEVICE_DETAIL``)."""

    address: int
    device_type: DeviceType | int
    secondary_type: SecondaryType | int
    firmware_version: int
    mac: str
    """MAC address as the lamp reports it (``XX:XX:XX:XX:XX:XX``)."""
    mac_bytes: bytes = field(repr=False)
    """The six raw MAC bytes from the response, needed to re-address a lamp."""

    @property
    def is_light(self) -> bool:
        return self.device_type in LIGHT_TYPES

    @property
    def is_gateway(self) -> bool:
        return self.device_type == DeviceType.GATEWAY

    @property
    def supports_color(self) -> bool:
        return self.device_type in {
            DeviceType.LIGHT_RGB,
            DeviceType.LIGHT_RGBW,
            DeviceType.LIGHT_RGBWC,
            DeviceType.LIGHT_BUNCH,
            DeviceType.LIGHT_BELT,
        }

    @property
    def supports_color_temp(self) -> bool:
        return self.device_type in {DeviceType.LIGHT_CCT, DeviceType.LIGHT_RGBWC}

    @property
    def supports_brightness(self) -> bool:
        return self.is_light


@dataclass(slots=True)
class Light:
    """Everything known about one lamp in the mesh."""

    address: int
    state: LightState
    details: DeviceDetails | None = None
    name: str | None = None
    groups: tuple[int, ...] | None = None
    """Group numbers (not addresses): group ``n`` is addressed as ``0x8000 + n``."""
    scenes: tuple[int, ...] | None = None
    power_on_memory: bool | None = None

    @property
    def online(self) -> bool:
        return self.state.online


@dataclass(slots=True, frozen=True)
class MeshTime:
    """A lamp's clock (``MeshTime``)."""

    year: int
    month: int
    day: int
    hour: int
    minute: int
    second: int

    def to_datetime(self) -> datetime:
        return datetime(self.year, self.month, self.day, self.hour, self.minute, self.second)

    @classmethod
    def from_datetime(cls, value: datetime) -> MeshTime:
        return cls(value.year, value.month, value.day, value.hour, value.minute, value.second)

    def to_params(self) -> bytes:
        return bytes(
            [
                self.year & 0xFF,
                (self.year >> 8) & 0xFF,
                self.month & 0xFF,
                self.day & 0xFF,
                self.hour & 0xFF,
                self.minute & 0xFF,
                self.second & 0xFF,
            ]
        )

    @classmethod
    def from_params(cls, params: bytes) -> MeshTime:
        if len(params) < 7:
            raise ValueError("time needs 7 bytes")
        return cls(params[0] | (params[1] << 8), params[2], params[3], params[4], params[5], params[6])
