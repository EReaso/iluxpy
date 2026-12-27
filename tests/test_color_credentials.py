from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from iluxpy.color import bytes_to_hs, hs_bytes_to_rgb, hs_to_bytes, hs_to_rgb, rgb_to_hs_bytes, rgb_to_hsl
from iluxpy.credentials import derive_password, generate_mesh_credentials, password_for_numbers


def test_rgb_to_hsl_matches_app(app_vectors: dict[str, Any]) -> None:
    for rgb, hsl in app_vectors["rgb2hsl"]:
        assert list(rgb_to_hsl(*rgb)) == hsl, rgb


def test_rgb_to_hs_bytes() -> None:
    assert rgb_to_hs_bytes(255, 0, 0) == (0, 255)
    assert rgb_to_hs_bytes(0, 0, 255) == (170, 255)
    assert rgb_to_hs_bytes(255, 255, 255)[1] == 0
    with pytest.raises(ValueError):
        rgb_to_hsl(256, 0, 0)


def test_hs_round_trip() -> None:
    assert hs_to_bytes(0, 100) == (0, 255)
    assert hs_to_bytes(360, 0) == (0, 0)
    # 50% HSV saturation maps to 1/3 (85) on the lamp's Rgb2Hsl curve, matching rgb_to_hs_bytes(128, 128, 255).
    assert hs_to_bytes(240, 50) == (170, 85)
    hue, sat = bytes_to_hs(170, 255)
    assert round(hue) == 240 and sat == 100
    assert bytes_to_hs(170, 85)[1] == pytest.approx(50.0, abs=0.5)
    # Exact round-trip across every saturation byte 0-255.
    for s in range(256):
        assert hs_to_bytes(*bytes_to_hs(42, s)) == (42, s)
    assert hs_bytes_to_rgb(0, 255) == (255, 0, 0)
    assert hs_bytes_to_rgb(0, 0) == (255, 255, 255)
    assert hs_bytes_to_rgb(0, 85) == (255, 128, 128)
    assert hs_to_rgb(0, 0) == (255, 255, 255)
    assert hs_to_rgb(30, 50) == (255, 191, 128)
    with pytest.raises(ValueError):
        hs_to_bytes(0, 101)
    with pytest.raises(ValueError):
        hs_to_rgb(0, 101)


@pytest.mark.parametrize(
    ("name", "password"),
    [
        ("LEMesh", "5188"),
        # 19th, 13:30 -> hour+1 = 14: (19+14+30)%10=3, 1+9=0 (mod 10), 1+4=5, 3+0=3
        ("191430", "3053"),
        ("010100", "2110"),
        ("312459", "4464"),
        ("My mesh", None),
        ("12345", None),
    ],
)
def test_derive_password(name: str, password: str | None) -> None:
    assert derive_password(name) == password


def test_generate_matches_app_algorithm() -> None:
    name, password = generate_mesh_credentials(datetime(2026, 12, 19, 13, 30))
    assert name == "191430"
    assert password == derive_password(name) == password_for_numbers(19, 14, 30)


def test_generate_skips_existing_names() -> None:
    name, _ = generate_mesh_credentials(datetime(2026, 12, 19, 13, 30), existing={"191430"})
    assert name == "191431"
    # 22:59 -> "192359"; bumping the minute past 59 rolls hour 24 over to the next day, like the app.
    name, _ = generate_mesh_credentials(datetime(2026, 12, 19, 22, 59), existing={"192359"})
    assert name == "200000"
