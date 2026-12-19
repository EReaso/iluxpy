from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

DATA = Path(__file__).parent / "data"


@pytest.fixture(scope="session")
def native_vectors() -> dict[str, Any]:
    """Produced by tools/gen_native_vectors.py from the app's libTelinkCrypto.so."""
    return json.loads((DATA / "native_vectors.json").read_text())


@pytest.fixture(scope="session")
def app_vectors() -> dict[str, Any]:
    """Outputs of the app's Java login and color routines, recorded once (no app code is included)."""
    return json.loads((DATA / "app_vectors.json").read_text())
