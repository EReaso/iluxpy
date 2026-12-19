from __future__ import annotations

import json
from typing import Any

import pytest

from iluxpy import cli
from iluxpy.const import DataType
from iluxpy.discovery import IluxAdvertisement
from iluxpy.mesh import IluxMesh
from iluxpy.simulator import SimulatedLamp, SimulatedMesh


@pytest.fixture
def sim(monkeypatch: pytest.MonkeyPatch) -> SimulatedMesh:
    sim = SimulatedMesh(
        "191430",
        "3053",
        [SimulatedLamp(0x81, mac="A4:C1:38:00:00:81", name="Desk"), SimulatedLamp(0x82, mac="A4:C1:38:00:00:82")],
    )
    adv = IluxAdvertisement(sim.ble_device.address, "191430", 0x81, 1, 4, 1, b"\x81\0\0\x38", -55)

    async def fake_find(mesh_name: str, timeout: float, address: str | None) -> Any:
        return (sim.ble_device, adv) if mesh_name == sim.mesh_name else None

    async def fake_discover(timeout: float, mesh_name: str | None) -> Any:
        return [(sim.ble_device, adv)]

    def fake_mesh(device: Any, mesh_name: str, password: str | None, **kwargs: Any) -> IluxMesh:
        return IluxMesh(device, mesh_name, password, mac=kwargs.get("mac"), client_factory=sim.client_factory)

    monkeypatch.setattr(cli, "find_mesh_device", fake_find)
    monkeypatch.setattr(cli, "discover", fake_discover)
    monkeypatch.setattr(cli, "IluxMesh", fake_mesh)
    return sim


def run(*argv: str) -> None:
    cli.main(list(argv))


def test_password_and_new_mesh(capsys: pytest.CaptureFixture[str]) -> None:
    run("password", "191430")
    assert capsys.readouterr().out.strip() == "3053"
    with pytest.raises(SystemExit):
        run("password", "Kitchen")
    run("new-mesh")
    out = capsys.readouterr().out
    assert out.startswith("name: ") and "password: " in out


def test_scan(sim: SimulatedMesh, capsys: pytest.CaptureFixture[str]) -> None:
    run("scan")
    out = capsys.readouterr().out
    assert "191430" in out and "3053" in out and "0x81" in out
    run("scan", "--json")
    assert json.loads(capsys.readouterr().out)[0]["mesh_name"] == "191430"


def test_status(sim: SimulatedMesh, capsys: pytest.CaptureFixture[str]) -> None:
    run("status", "-m", "191430", "--wait", "0.1", "--names")
    out = capsys.readouterr().out
    assert "0x81" in out and "name='Desk'" in out and "0x82" in out
    run("status", "-m", "191430", "--wait", "0.1", "--json")
    data = json.loads(capsys.readouterr().out)
    assert [light["address"] for light in data] == [0x81, 0x82]


def test_control_commands(sim: SimulatedMesh) -> None:
    desk, other = sim.lamps
    run("on", "-m", "191430", "--to", "0x81", "-b", "20")
    assert desk.is_on and desk.brightness == 20 and not other.is_on
    run("color", "-m", "191430", "--to", "0x81", "00ff00")
    assert desk.data_type == DataType.COLOR and desk.hue == 85
    run("color", "-m", "191430", "--hs", "240", "100")
    assert other.hue == 170
    run("ct", "-m", "191430", "--to", "0x82", "30")
    assert other.color_temp == 30
    run("effect", "-m", "191430", "seven-colors", "--speed", "100")
    assert desk.data_type == DataType.DYNAMIC and desk.effect == 3
    run("effect", "-m", "191430", "stop")
    assert desk.data_type != DataType.DYNAMIC
    run("brightness", "-m", "191430", "200")
    assert other.brightness == 200
    run("off", "-m", "191430")
    assert not desk.is_on and not other.is_on
    run("group", "-m", "191430", "--to", "0x82", "add", "2")
    run("off", "-m", "191430", "--group", "2")
    assert other.groups == [2]
    run("name", "-m", "191430", "--to", "0x82", "Shelf")
    assert other.name == "Shelf"
    run("memory", "-m", "191430", "off")
    assert not desk.power_on_memory
    run("raw", "-m", "191430", "--to", "0x81", "0xF3", "0101")
    assert desk.is_on


def test_queries_print(sim: SimulatedMesh, capsys: pytest.CaptureFixture[str]) -> None:
    run("name", "-m", "191430", "--to", "0x81")
    run("group", "-m", "191430", "--to", "0x81", "list")
    run("memory", "-m", "191430", "--to", "0x81")
    assert capsys.readouterr().out.split() == ["Desk", "(none)", "on"]


def test_reset_needs_confirmation(sim: SimulatedMesh) -> None:
    with pytest.raises(SystemExit, match="--yes"):
        run("reset", "-m", "191430", "--to", "0x82")
    assert len(sim.lamps) == 2
    run("reset", "-m", "191430", "--to", "0x82", "--yes")
    assert [lamp.address for lamp in sim.lamps] == [0x81]


def test_errors(sim: SimulatedMesh) -> None:
    with pytest.raises(SystemExit, match="No lamp in mesh"):
        run("on", "-m", "999999")
    with pytest.raises(SystemExit, match="error: lamp"):
        run("on", "-m", "191430", "-p", "0000")
    with pytest.raises(SystemExit, match="--to"):
        run("name", "-m", "191430")
    with pytest.raises(SystemExit):
        run("effect", "-m", "191430", "disco")
