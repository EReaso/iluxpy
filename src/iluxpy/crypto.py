"""Telink mesh cryptography as used by iLUX Mesh lamps.

Everything here is a pure function and is tested against vectors produced by the app's own
code (``tests/data``): the Java login logic run on a JVM, and the native ``libTelinkCrypto.so``
run under emulation.

Terminology:

* ``telink_encrypt`` is Telink's ``aes_att_encryption``: AES-128-ECB with key, input and output
  byte-reversed.
* A *command* is the 20-byte packet written to the command characteristic. Bytes 0-2 are a
  sequence number, 3-4 a 2-byte MIC and 5-19 the encrypted body.
* A *notification* is the 20-byte packet a lamp sends back: bytes 0-2 sequence number,
  3-4 source address, 5-6 MIC and 7-19 the encrypted body.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import (
    MAX_CREDENTIAL_LENGTH,
    PAIR_OPCODE_FAILED,
    PAIR_OPCODE_REQUEST,
    PAIR_OPCODE_RESPONSE,
    VENDOR_ID_BYTES,
)
from .exceptions import AuthenticationError, InvalidCredentialsError, ProtocolError

MIC_LENGTH = 2
PACKET_LENGTH = 20
COMMAND_PARAMS_LENGTH = 10


def _aes_ecb(key: bytes, block: bytes) -> bytes:
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(block) + encryptor.finalize()


def telink_encrypt(key: bytes, data: bytes) -> bytes:
    """Telink ``aes_att_encryption``: AES-ECB over byte-reversed key/data, output reversed."""
    if len(key) != 16 or len(data) != 16:
        raise ValueError("key and data must be 16 bytes")
    return _aes_ecb(key[::-1], data[::-1])[::-1]


def mac_to_bytes(mac: str) -> bytes:
    """Return a MAC address as the app's ``getMacBytes()`` does: six bytes, reversed."""
    raw = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(raw) != 6:
        raise ValueError(f"not a MAC address: {mac!r}")
    return raw[::-1]


# --- Packet encryption (aes_att_encryption_packet / aes_att_decryption_packet) -------------------


def _mic(key: bytes, nonce: bytes, payload: bytes) -> bytes:
    block = bytearray(16)
    block[:8] = nonce
    block[8] = len(payload)
    block = bytearray(telink_encrypt(key, bytes(block)))
    for i, byte in enumerate(payload):
        block[i & 15] ^= byte
        if (i & 15) == 15 or i == len(payload) - 1:
            block = bytearray(telink_encrypt(key, bytes(block)))
    return bytes(block[:MIC_LENGTH])


def _ctr(key: bytes, nonce: bytes, payload: bytes) -> bytes:
    counter = bytearray(16)
    counter[1:9] = nonce
    out = bytearray(payload)
    stream = b""
    for i in range(len(out)):
        if (i & 15) == 0:
            stream = telink_encrypt(key, bytes(counter))
            counter[0] = (counter[0] + 1) & 0xFF
        out[i] ^= stream[i & 15]
    return bytes(out)


def encrypt_packet(key: bytes, nonce: bytes, payload: bytes) -> tuple[bytes, bytes]:
    """Return ``(mic, ciphertext)`` for ``payload``, as ``aes_att_encryption_packet`` does."""
    if len(nonce) != 8:
        raise ValueError("nonce must be 8 bytes")
    return _mic(key, nonce, payload), _ctr(key, nonce, payload)


def decrypt_packet(key: bytes, nonce: bytes, mic: bytes, ciphertext: bytes) -> bytes | None:
    """Decrypt ``ciphertext``; return ``None`` if the MIC does not match."""
    if len(nonce) != 8:
        raise ValueError("nonce must be 8 bytes")
    plain = _ctr(key, nonce, ciphertext)
    if _mic(key, nonce, plain) != bytes(mic):
        return None
    return plain


# --- Login ----------------------------------------------------------------------------------------


def pad_credential(value: str | bytes) -> bytes:
    """Encode a mesh name or password the way the app does (UTF-8, zero-padded to 16)."""
    raw = value.encode() if isinstance(value, str) else bytes(value)
    if not raw:
        raise InvalidCredentialsError("mesh name and password must not be empty")
    if len(raw) > MAX_CREDENTIAL_LENGTH:
        raise InvalidCredentialsError(f"{raw!r} is longer than {MAX_CREDENTIAL_LENGTH} bytes")
    return raw.ljust(MAX_CREDENTIAL_LENGTH, b"\0")


def _name_xor_password(name: str | bytes, password: str | bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(pad_credential(name), pad_credential(password), strict=True))


def make_pair_request(name: str | bytes, password: str | bytes, login_random: bytes) -> bytes:
    """Build the 17-byte login request written to the pair characteristic."""
    if len(login_random) != 8:
        raise ValueError("login_random must be 8 bytes")
    proof = telink_encrypt(login_random + bytes(8), _name_xor_password(name, password))
    return bytes([PAIR_OPCODE_REQUEST]) + login_random + proof[:8]


def make_pair_response(name: str | bytes, password: str | bytes, device_random: bytes) -> bytes:
    """Build the response a lamp gives to a valid login (used for testing and simulation)."""
    if len(device_random) != 8:
        raise ValueError("device_random must be 8 bytes")
    proof = telink_encrypt(device_random + bytes(8), _name_xor_password(name, password))
    return bytes([PAIR_OPCODE_RESPONSE]) + device_random + proof[:8]


def make_session_key(name: str | bytes, password: str | bytes, login_random: bytes, device_random: bytes) -> bytes:
    """Derive the 16-byte session key from both random values."""
    return telink_encrypt(_name_xor_password(name, password), login_random + device_random)


def check_pair_response(
    name: str | bytes, password: str | bytes, login_random: bytes, response: bytes | bytearray
) -> bytes:
    """Validate the pair characteristic's response and return the session key.

    Raises :class:`AuthenticationError` if the lamp rejected the login or its proof is wrong
    (which is what a wrong mesh name or password looks like).
    """
    response = bytes(response)
    if not response:
        raise ProtocolError("empty pair response")
    if response[0] == PAIR_OPCODE_FAILED:
        raise AuthenticationError("lamp rejected the login (wrong mesh name or password?)")
    if len(response) < 17:
        raise ProtocolError(f"pair response too short: {response.hex()}")
    device_random = response[1:9]
    if response[1:17] != make_pair_response(name, password, device_random)[1:17]:
        raise AuthenticationError("lamp's login proof did not match (wrong mesh name or password?)")
    return make_session_key(name, password, login_random, device_random)


def new_login_random() -> bytes:
    return secrets.token_bytes(8)


# --- Commands and notifications -------------------------------------------------------------------


def command_nonce(mac: bytes, sequence: int) -> bytes:
    """Nonce for an outgoing command (``MeshController.getSecIVM``).

    ``mac`` is the reversed MAC from :func:`mac_to_bytes`; only its first four bytes are used.
    """
    return bytes(mac[:4]) + b"\x01" + (sequence & 0xFFFFFF).to_bytes(3, "little")


def notification_nonce(mac: bytes, packet: bytes) -> bytes:
    """Nonce for an incoming notification (``MeshController.getSecIVS`` plus the packet header)."""
    return bytes(mac[:3]) + bytes(packet[:5])


def build_command(sequence: int, destination: int, opcode: int, params: bytes = b"") -> bytes:
    """Build the 20-byte plaintext command (MIC bytes left as zero)."""
    if len(params) > COMMAND_PARAMS_LENGTH:
        raise ValueError(f"at most {COMMAND_PARAMS_LENGTH} parameter bytes, got {len(params)}")
    packet = bytearray(PACKET_LENGTH)
    packet[0:3] = (sequence & 0xFFFFFF).to_bytes(3, "little")
    packet[5:7] = (destination & 0xFFFF).to_bytes(2, "little")
    packet[7] = opcode & 0xFF
    packet[8:10] = VENDOR_ID_BYTES
    packet[10 : 10 + len(params)] = params
    return bytes(packet)


def encrypt_command(session_key: bytes, mac: bytes, plaintext: bytes) -> bytes:
    """Encrypt a plaintext command from :func:`build_command`."""
    sequence = int.from_bytes(plaintext[0:3], "little")
    mic, body = encrypt_packet(session_key, command_nonce(mac, sequence), plaintext[5:])
    return plaintext[:3] + mic + body


def decrypt_command(session_key: bytes, mac: bytes, packet: bytes) -> bytes | None:
    """Decrypt a command (what a lamp does); returns the plaintext or ``None``."""
    sequence = int.from_bytes(packet[0:3], "little")
    body = decrypt_packet(session_key, command_nonce(mac, sequence), packet[3:5], packet[5:])
    if body is None:
        return None
    return bytes(packet[:3]) + b"\0\0" + body


def encrypt_notification(session_key: bytes, mac: bytes, plaintext: bytes) -> bytes:
    """Encrypt a notification (what a lamp does); used for tests and simulation."""
    mic, body = encrypt_packet(session_key, notification_nonce(mac, plaintext), plaintext[7:])
    return plaintext[:5] + mic + body


def decrypt_notification(session_key: bytes, mac: bytes, packet: bytes) -> bytes | None:
    """Decrypt a notification; returns the 20-byte plaintext, or ``None`` if the MIC is wrong."""
    packet = bytes(packet)
    if len(packet) < 8:
        return None
    body = decrypt_packet(session_key, notification_nonce(mac, packet), packet[5:7], packet[7:])
    if body is None:
        return None
    return packet[:7] + body


@dataclass(slots=True)
class SequenceCounter:
    """3-byte command sequence counter, starting at a random value like the app does."""

    value: int = 0

    def __post_init__(self) -> None:
        if self.value == 0:
            self.value = secrets.randbelow(0xFFFFFE) + 1

    def next(self) -> int:
        if self.value >= 0xFFFFFF:
            self.value = secrets.randbelow(0xFFFFFE) + 1
        self.value += 1
        return self.value
