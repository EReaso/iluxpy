from __future__ import annotations

from typing import Any

import pytest

from iluxpy import crypto
from iluxpy.exceptions import AuthenticationError, InvalidCredentialsError, ProtocolError


def h(value: str) -> bytes:
    return bytes.fromhex(value)


def test_telink_encrypt_matches_native(native_vectors: dict[str, Any]) -> None:
    for v in native_vectors["aes_att_encryption"]:
        assert crypto.telink_encrypt(h(v["key"]), h(v["data"])).hex() == v["out"]


def test_encrypt_packet_matches_native(native_vectors: dict[str, Any]) -> None:
    for v in native_vectors["encrypt_packet"]:
        mic, cipher = crypto.encrypt_packet(h(v["key"]), h(v["iv"]), h(v["plain"]))
        assert (mic.hex(), cipher.hex()) == (v["mic"], v["cipher"])
        assert crypto.decrypt_packet(h(v["key"]), h(v["iv"]), mic, cipher) == h(v["plain"])


def test_decrypt_packet_rejects_bad_mic(native_vectors: dict[str, Any]) -> None:
    v = native_vectors["encrypt_packet"][0]
    bad_mic = bytes([h(v["mic"])[0] ^ 1, h(v["mic"])[1]])
    assert crypto.decrypt_packet(h(v["key"]), h(v["iv"]), bad_mic, h(v["cipher"])) is None


def test_command_packets_match_native(native_vectors: dict[str, Any]) -> None:
    for v in native_vectors["command"]:
        plain = crypto.build_command(v["seq"], v["dst"], v["opcode"], h(v["params"]))
        mac = crypto.mac_to_bytes(v["mac"])
        packet = crypto.encrypt_command(h(v["session_key"]), mac, plain)
        assert packet.hex() == v["packet"]
        assert crypto.decrypt_command(h(v["session_key"]), mac, packet) == plain


def test_notifications_match_native(native_vectors: dict[str, Any]) -> None:
    for v in native_vectors["notification"]:
        mac = crypto.mac_to_bytes(v["mac"])
        plain = crypto.decrypt_notification(h(v["session_key"]), mac, h(v["packet"]))
        assert plain is not None and plain.hex() == v["plain"]
        assert crypto.encrypt_notification(h(v["session_key"]), mac, plain).hex() == v["packet"]


def test_tampered_notification_is_dropped(native_vectors: dict[str, Any]) -> None:
    v = native_vectors["notification"][0]
    packet = bytearray(h(v["packet"]))
    packet[12] ^= 0x40
    assert crypto.decrypt_notification(h(v["session_key"]), crypto.mac_to_bytes(v["mac"]), bytes(packet)) is None


def test_login_matches_app(app_vectors: dict[str, Any]) -> None:
    for v in app_vectors["login"]:
        name, password = v["name"], v["password"]
        login_random, device_random = h(v["login_random"]), h(v["device_random"])
        assert crypto.make_pair_request(name, password, login_random).hex() == v["pair_request"]
        assert crypto.make_pair_response(name, password, device_random).hex() == v["pair_response"]
        key = crypto.check_pair_response(name, password, login_random, h(v["pair_response"]))
        assert key.hex() == v["session_key"]


def test_login_with_wrong_password_fails(app_vectors: dict[str, Any]) -> None:
    v = app_vectors["login"][0]
    with pytest.raises(AuthenticationError):
        crypto.check_pair_response(v["name"], "0000", h(v["login_random"]), h(v["pair_response"]))


def test_login_rejected_by_lamp() -> None:
    with pytest.raises(AuthenticationError):
        crypto.check_pair_response("LEMesh", "5188", bytes(8), b"\x0e" + bytes(16))
    with pytest.raises(ProtocolError):
        crypto.check_pair_response("LEMesh", "5188", bytes(8), b"\x0d\x01")
    with pytest.raises(ProtocolError):
        crypto.check_pair_response("LEMesh", "5188", bytes(8), b"")


def test_credential_validation() -> None:
    assert crypto.pad_credential("LEMesh") == b"LEMesh" + bytes(10)
    with pytest.raises(InvalidCredentialsError):
        crypto.pad_credential("")
    with pytest.raises(InvalidCredentialsError):
        crypto.pad_credential("x" * 17)


def test_mac_to_bytes() -> None:
    assert crypto.mac_to_bytes("A4:C1:38:01:02:03") == bytes([3, 2, 1, 0x38, 0xC1, 0xA4])
    with pytest.raises(ValueError):
        crypto.mac_to_bytes("A4:C1:38")


def test_command_nonce_layout() -> None:
    mac = crypto.mac_to_bytes("A4:C1:38:01:02:03")
    assert crypto.command_nonce(mac, 0x123456) == bytes([3, 2, 1, 0x38, 1, 0x56, 0x34, 0x12])


def test_build_command_layout() -> None:
    plain = crypto.build_command(0x010203, 0xFFFF, 0xF3, b"\x01\x01")
    assert plain.hex() == "0302010000fffff311020101" + "00" * 8
    with pytest.raises(ValueError):
        crypto.build_command(1, 1, 1, bytes(11))


def test_sequence_counter_wraps() -> None:
    counter = crypto.SequenceCounter(0xFFFFFE)
    assert counter.next() == 0xFFFFFF
    assert 1 < counter.next() <= 0xFFFFFF
