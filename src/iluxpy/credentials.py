"""Mesh names and passwords.

When you create a mesh in the iLUX Mesh app it names it after the current date and time,
``DDHHMM`` (day of month, hour + 1, minute), and computes a 4-digit password from those digits
(``SelectScanFragment.gotoScan``). The lamps advertise the mesh name, so the password of any
app-created mesh can be worked out from what is on the air. No account or cloud is needed.

New and factory-reset lamps live in the default mesh ``LEMesh`` / ``5188``.
"""

from __future__ import annotations

import re
from datetime import datetime

from .const import DEFAULT_MESH_NAME, DEFAULT_MESH_PASSWORD

_APP_NAME = re.compile(r"^(\d{2})(\d{2})(\d{2})$")


def _digit_sum(value: int) -> int:
    return ((value % 10) + (value // 10)) % 10


def password_for_numbers(day: int, hour: int, minute: int) -> str:
    """Password the app assigns to a mesh named ``f"{day:02}{hour:02}{minute:02}"``."""
    return f"{(day + hour + minute) % 10}{_digit_sum(day)}{_digit_sum(hour)}{_digit_sum(minute)}"


def derive_password(mesh_name: str) -> str | None:
    """Return the password for a mesh created by the iLUX Mesh app, or ``None`` if unknown.

    Works for the default mesh and for app-generated ``DDHHMM`` names. A mesh shared to you by
    QR code keeps its original name, so this works for those too.
    """
    if mesh_name == DEFAULT_MESH_NAME:
        return DEFAULT_MESH_PASSWORD
    match = _APP_NAME.match(mesh_name)
    if match is None:
        return None
    day, hour, minute = (int(part) for part in match.groups())
    return password_for_numbers(day, hour, minute)


def is_default_mesh(mesh_name: str | None) -> bool:
    """True for the mesh that unprovisioned (new or reset) lamps advertise."""
    return mesh_name == DEFAULT_MESH_NAME


def generate_mesh_credentials(
    now: datetime | None = None, existing: set[str] | frozenset[str] = frozenset()
) -> tuple[str, str]:
    """Create a new ``(name, password)`` the same way the app does.

    ``existing`` holds names to avoid; like the app, the minute is bumped until the name is free.
    """
    now = now or datetime.now()
    day, hour, minute = now.day, now.hour + 1, now.minute
    while True:
        name = f"{day:02d}{hour:02d}{minute:02d}"
        if name not in existing:
            return name, password_for_numbers(day, hour, minute)
        minute += 1
        if minute > 59:
            minute = 0
            hour += 1
            if hour > 23:
                hour = 0
                day += 1
