"""Color conversions matching the iLUX Mesh app.

Lamps take color as two bytes, hue and saturation (0-255 each). Brightness is a separate
"level". The app converts RGB with ``ColorUtils.Rgb2Hsl``, whose saturation formula has a
quirk: it always uses ``(max - min) / (max + min)``, even for light colors. :func:`rgb_to_hsl`
copies that exactly (including Java's 32-bit float rounding), so ``set_rgb`` gives the same
result as picking the color in the app. Use the hue/saturation functions to set exact HS values
instead.
"""

from __future__ import annotations

import colorsys
import struct

_F32 = struct.Struct("<f")


def _f(x: float) -> float:
    """Round to IEEE-754 single precision, like a Java ``float``."""
    return float(_F32.unpack(_F32.pack(x))[0])


def rgb_to_hsl(red: int, green: int, blue: int) -> tuple[int, int, int]:
    """Port of the app's ``ColorUtils.Rgb2Hsl``: returns ``(hue, saturation, lightness)`` bytes."""
    for value in (red, green, blue):
        if not 0 <= value <= 255:
            raise ValueError("RGB components must be 0-255")
    r, g, b = _f(red / 255.0), _f(green / 255.0), _f(blue / 255.0)
    c_max, c_min = max(r, g, b), min(r, g, b)
    total, delta = _f(c_max + c_min), _f(c_max - c_min)
    light = _f(total / 2.0)
    if c_max == c_min:
        hue = 0.0
    elif c_max == r and g >= b:
        hue = _f(_f(_f(_f(g - b) * 60.0) / delta) + 0.0)
    elif c_max == r:
        hue = _f(_f(_f(_f(g - b) * 60.0) / delta) + 360.0)
    elif c_max == g:
        hue = _f(_f(_f(_f(b - r) * 60.0) / delta) + 120.0)
    else:
        hue = _f(_f(_f(_f(r - g) * 60.0) / delta) + 240.0)
    # The app's condition ``0 < l || l <= 0.5`` is always true here, so this is the only branch.
    sat = 0.0 if light == 0.0 or c_max == c_min else _f(delta / total)
    hue = min(max(hue, 0.0), 360.0)
    sat = min(max(sat, 0.0), 1.0)
    light = min(max(light, 0.0), 1.0)
    return int(_f(_f(hue / 360.0) * 255.0)), int(_f(sat * 255.0)), int(_f(light * 255.0))


def rgb_to_hs_bytes(red: int, green: int, blue: int) -> tuple[int, int]:
    """Hue and saturation bytes the app would send for an RGB color."""
    hue, sat, _ = rgb_to_hsl(red, green, blue)
    return hue, sat


def hs_to_bytes(hue: float, saturation: float) -> tuple[int, int]:
    """Convert HSV hue in degrees (0-360) and saturation in percent (0-100) to lamp bytes.

    Lamps expect saturation on the app's ``Rgb2Hsl`` scale ``s / (2 - s)`` (the inverse of
    ``HSL(H, S, L=0.5)`` chromaticity), so full-brightness HSV colors match :func:`rgb_to_hs_bytes`.
    """
    if not 0 <= saturation <= 100:
        raise ValueError("saturation must be 0-100")
    hue = hue % 360.0
    sat = saturation / 100.0
    lamp_sat = sat / (2.0 - sat) if sat > 0.0 else 0.0
    return min(round(hue / 360.0 * 255.0), 255), round(lamp_sat * 255.0)


def bytes_to_hs(hue: int, saturation: int) -> tuple[float, float]:
    """Convert lamp hue/saturation bytes to HSV degrees (0-360) and percent (0-100)."""
    lamp_sat = saturation / 255.0
    hsv_sat = (2.0 * lamp_sat) / (1.0 + lamp_sat)
    return hue / 255.0 * 360.0, hsv_sat * 100.0


def hs_to_rgb(hue: float, saturation: float) -> tuple[int, int, int]:
    """Convert HSV hue in degrees (0-360) and saturation in percent (0-100) to full-brightness RGB."""
    if not 0 <= saturation <= 100:
        raise ValueError("saturation must be 0-100")
    r, g, b = colorsys.hsv_to_rgb((hue % 360.0) / 360.0, saturation / 100.0, 1.0)
    return round(r * 255), round(g * 255), round(b * 255)


def hs_bytes_to_rgb(hue: int, saturation: int) -> tuple[int, int, int]:
    """Full-brightness RGB matching lamp hue/saturation bytes."""
    return hs_to_rgb(*bytes_to_hs(hue, saturation))
