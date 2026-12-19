"""Generate reference vectors by running the app's native Telink crypto under emulation.

The iLUX Mesh app ships ``libTelinkCrypto.so``. This script loads the x86_64 build into
`unicorn <https://www.unicorn-engine.org/>`_ and calls its routines directly, so iluxpy's
pure-Python crypto can be tested against the real implementation.

Usage (the .so comes from ``apktool d com.aifen.mesh.ble.apk``)::

    uv run --with unicorn --with pyelftools python tools/gen_native_vectors.py \
        path/to/lib/x86_64/libTelinkCrypto.so > tests/data/native_vectors.json

Function offsets are for iLUX Mesh 8.0.4 (versionCode 16).
"""

from __future__ import annotations

import json
import random
import sys

from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection
from unicorn import UC_ARCH_X86, UC_MODE_64, Uc
from unicorn.x86_const import (
    UC_X86_REG_R8,
    UC_X86_REG_R9,
    UC_X86_REG_RAX,
    UC_X86_REG_RCX,
    UC_X86_REG_RDI,
    UC_X86_REG_RDX,
    UC_X86_REG_RSI,
    UC_X86_REG_RSP,
)

AES_ATT_ENCRYPTION = 0x1310
AES_ATT_ENCRYPTION_PACKET = 0x1790
AES_ATT_DECRYPTION_PACKET = 0x1990

BASE, STACK, HEAP, RET = 0x10000000, 0x20000000, 0x30000000, 0x40000000
ARG_REGS = [UC_X86_REG_RDI, UC_X86_REG_RSI, UC_X86_REG_RDX, UC_X86_REG_RCX, UC_X86_REG_R8, UC_X86_REG_R9]


class NativeCrypto:
    def __init__(self, path: str) -> None:
        raw = open(path, "rb").read()
        elf = ELFFile(open(path, "rb"))
        mu = Uc(UC_ARCH_X86, UC_MODE_64)
        mu.mem_map(0, 0x1000)  # imported symbols (stack guard) resolve to a zero page
        for seg in elf.iter_segments():
            if seg["p_type"] != "PT_LOAD":
                continue
            lo = (BASE + seg["p_vaddr"]) & ~0xFFF
            hi = (BASE + seg["p_vaddr"] + seg["p_memsz"] + 0xFFF) & ~0xFFF
            try:
                mu.mem_map(lo, hi - lo)
            except Exception:  # overlapping page already mapped
                pass
            mu.mem_write(BASE + seg["p_vaddr"], raw[seg["p_offset"] : seg["p_offset"] + seg["p_filesz"]])
        for sec in elf.iter_sections():
            if isinstance(sec, RelocationSection):
                for rel in sec.iter_relocations():
                    if rel["r_info_type"] == 8:  # R_X86_64_RELATIVE
                        value = BASE + rel["r_addend"]
                    else:
                        value = 0x800
                    mu.mem_write(BASE + rel["r_offset"], value.to_bytes(8, "little"))
        mu.mem_map(STACK, 0x100000)
        mu.mem_map(HEAP, 0x10000)
        mu.mem_map(RET, 0x1000)
        mu.mem_write(RET, b"\xf4")  # hlt
        self.mu = mu

    def _call(self, addr: int, *args: int) -> int:
        for reg, value in zip(ARG_REGS, args):
            self.mu.reg_write(reg, value)
        sp = STACK + 0x80000
        self.mu.mem_write(sp, RET.to_bytes(8, "little"))
        self.mu.reg_write(UC_X86_REG_RSP, sp)
        self.mu.emu_start(BASE + addr, RET)
        return self.mu.reg_read(UC_X86_REG_RAX)

    def _buf(self, off: int, data: bytes) -> int:
        self.mu.mem_write(HEAP + off, bytes(data))
        return HEAP + off

    def _read(self, off: int, n: int) -> bytes:
        return bytes(self.mu.mem_read(HEAP + off, n))

    def aes_att_encryption(self, key: bytes, data: bytes) -> bytes:
        self._call(AES_ATT_ENCRYPTION, self._buf(0, key), self._buf(0x100, data), self._buf(0x200, bytes(16)))
        return self._read(0x200, 16)

    def encrypt_packet(self, key: bytes, iv: bytes, payload: bytes) -> tuple[bytes, bytes]:
        n = len(payload)
        self._call(
            AES_ATT_ENCRYPTION_PACKET,
            self._buf(0, key),
            self._buf(0x100, iv),
            self._buf(0x200, b"\0\0"),
            2,
            self._buf(0x300, payload),
            n,
        )
        return self._read(0x200, 2), self._read(0x300, n)

    def decrypt_packet(self, key: bytes, iv: bytes, mic: bytes, payload: bytes) -> tuple[bool, bytes]:
        n = len(payload)
        ok = self._call(
            AES_ATT_DECRYPTION_PACKET,
            self._buf(0, key),
            self._buf(0x100, iv),
            self._buf(0x200, mic),
            2,
            self._buf(0x300, payload),
            n,
        )
        # aes_att_decryption_packet returns 1 when the MIC matches, 0 otherwise
        return (ok & 0xFF) == 1, self._read(0x300, n)

    # Java_com_telink_crypto_AES_encryptCmd: aes_att_encryption_packet(sk, iv, cmd+3, 2, cmd+5, len-5)
    def encrypt_cmd(self, cmd: bytes, iv: bytes, sk: bytes) -> bytes:
        mic, enc = self.encrypt_packet(sk, iv, cmd[5:])
        return cmd[:3] + mic + enc

    # Java_com_telink_crypto_AES_decryptCmd: aes_att_decryption_packet(sk, iv, cmd+5, 2, cmd+7, len-7)
    def decrypt_cmd(self, cmd: bytes, iv: bytes, sk: bytes) -> tuple[bool, bytes]:
        ok, dec = self.decrypt_packet(sk, iv, cmd[5:7], cmd[7:])
        return ok, cmd[:7] + dec


def mac_bytes(mac: str) -> bytes:
    """Peripheral.getMacBytes(): the MAC address with its bytes reversed."""
    return bytes.fromhex(mac.replace(":", ""))[::-1]


def main() -> None:
    native = NativeCrypto(sys.argv[1])
    rng = random.Random(4321)
    rnd = lambda n: bytes(rng.getrandbits(8) for _ in range(n))  # noqa: E731
    out: dict[str, list[dict[str, object]]] = {
        "aes_att_encryption": [],
        "encrypt_packet": [],
        "command": [],
        "notification": [],
    }

    for _ in range(8):
        key, data = rnd(16), rnd(16)
        out["aes_att_encryption"].append(
            {"key": key.hex(), "data": data.hex(), "out": native.aes_att_encryption(key, data).hex()}
        )

    for n in (13, 15, 15, 16, 20, 33):
        key, iv, payload = rnd(16), rnd(8), rnd(n)
        mic, enc = native.encrypt_packet(key, iv, payload)
        ok, dec = native.decrypt_packet(key, iv, mic, enc)
        assert ok and dec == payload
        out["encrypt_packet"].append(
            {"key": key.hex(), "iv": iv.hex(), "plain": payload.hex(), "mic": mic.hex(), "cipher": enc.hex()}
        )

    # Full command packets, built exactly like MeshController.sendCommand / getSecIVM.
    for _ in range(6):
        sk = rnd(16)
        mac = ":".join(f"{b:02X}" for b in rnd(6))
        seq = rng.randrange(1, 0xFFFFFF)
        dst = rng.choice([0xFFFF, 0x0081, 0x8001, 0x00FE])
        opcode = rng.choice([0xF3, 0xEA, 0xD7, 0xEF])
        params = rnd(rng.randrange(0, 11))
        cmd = bytearray(20)
        cmd[0:3] = seq.to_bytes(3, "little")
        cmd[5:7] = dst.to_bytes(2, "little")
        cmd[7] = opcode
        cmd[8:10] = b"\x11\x02"
        cmd[10 : 10 + len(params)] = params
        iv = mac_bytes(mac)[:4] + b"\x01" + seq.to_bytes(3, "little")
        packet = native.encrypt_cmd(bytes(cmd), iv, sk)
        out["command"].append(
            {
                "session_key": sk.hex(),
                "mac": mac,
                "seq": seq,
                "dst": dst,
                "opcode": opcode,
                "params": params.hex(),
                "packet": packet.hex(),
            }
        )

    # Notifications as a lamp would send them; decrypted with the app's getSecIVS nonce.
    for _ in range(6):
        sk = rnd(16)
        mac = ":".join(f"{b:02X}" for b in rnd(6))
        plain = bytearray(rnd(20))
        plain[5:7] = b"\0\0"
        plain[8:10] = b"\x11\x02"
        iv = mac_bytes(mac)[:3] + bytes(plain[0:5])
        mic, enc = native.encrypt_packet(sk, iv, bytes(plain[7:]))
        packet = bytes(plain[:5]) + mic + enc
        ok, dec = native.decrypt_cmd(packet, iv, sk)
        assert ok and dec[7:] == plain[7:]
        out["notification"].append(
            {
                "session_key": sk.hex(),
                "mac": mac,
                "packet": packet.hex(),
                "plain": (packet[:7] + dec[7:]).hex(),
            }
        )

    json.dump(out, sys.stdout, indent=1)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
