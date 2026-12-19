# iLUX Mesh Bluetooth protocol

This describes how the **iLUX Mesh** Android app (`com.aifen.mesh.ble` 8.0.4, by Lighting EVER /
LEPRO) talks to its lamps. It was worked out by decompiling the app (jadx + apktool) and checking
details against its smali and its native `libTelinkCrypto.so`. Class and method names below refer
to the decompiled app.

The lamps use **Telink's proprietary BLE mesh** (not Bluetooth SIG Mesh). iLUX adds its own command
set on top.

## GATT

| UUID | Name | Use |
|---|---|---|
| `00010203-0405-0607-0809-0a0b0c0d1910` | Telink SmartLight service | |
| `…1914` | pair | login: write request, read response |
| `…1912` | command | encrypted commands (write with response) |
| `…1911` | notify | encrypted status; enable notifications, then write `01` |
| `…1913` | OTA | firmware update (not used here) |
| `0000180a-…` | Device Information | firmware/hardware revision, model, manufacturer |

## Advertisement

* Local name: the **mesh name**.
* Manufacturer data, company ID `0x0211` (Telink, bytes `11 02`). The app reads the second
  manufacturer-data record of the raw scan record (`MeshScan1.filter`). After the company ID:

| Offset | Size | Field |
|---|---|---|
| 0 | 2 | mesh UUID |
| 2 | 4 | MAC (low bytes) |
| 6 | 2 | product UUID |
| 8 | 1 | status |
| 9 | 2 | mesh address, little-endian |

## Mesh names and passwords

* New and factory-reset lamps join `LEMesh` / `5188` (`MeshParameters`).
* When the user creates a mesh, the app names it `DDHHMM` from the current time: day of month,
  **hour + 1**, minute. If that name is taken it bumps the minute, carrying into the hour and day.
  The password is derived from the same numbers (`SelectScanFragment.gotoScan`):

  ```
  password = f"{(D + H + M) % 10}{ds(D)}{ds(H)}{ds(M)}"   where ds(x) = (x % 10 + x // 10) % 10
  ```

  So anyone who can see a lamp's advertisement can work out its password. iluxpy uses this so
  no credentials need to be entered.
* Name and password are UTF-8, at most 16 bytes, zero-padded to 16 for login.

## Crypto primitives

`telink_encrypt(key, data)` = `reverse(AES-128-ECB(reverse(key), reverse(data)))` (Telink's
`aes_att_encryption`). The app's Java `AES.encrypt(key, data)` is the same thing without the final
reversal.

### Login

1. `nx = pad16(name) XOR pad16(password)`; `r1` = 8 random bytes.
2. Write to pair: `0C ‖ r1 ‖ telink_encrypt(r1 ‖ 00×8, nx)[0:8]` (17 bytes).
3. Read pair. `0E…` means rejected. Otherwise `0D ‖ r2 ‖ proof`, where
   `proof == telink_encrypt(r2 ‖ 00×8, nx)[0:8]` (the app checks this).
4. Session key `sk = telink_encrypt(nx, r1 ‖ r2)`.
5. Enable notifications on notify and write `01` to it. The connected lamp then forwards mesh
   status.

### Packet encryption (`aes_att_encryption_packet`)

For an 8-byte nonce `n` and payload `P`:

* **MIC:** `b = telink_encrypt(sk, n ‖ len(P) ‖ 00×7)`. Then for each 16-byte block of `P`,
  `b = telink_encrypt(sk, b XOR block)`. MIC = `b[0:2]`.
* **Cipher:** CTR mode with counter block `ctr ‖ n ‖ 00×7`, where `ctr` starts at 0 and
  increments per 16-byte block. Keystream = `telink_encrypt(sk, counter_block)`.

### Commands (written to `…1912`)

Plaintext (20 bytes, `MeshController.sendCommand`):

| Offset | Field |
|---|---|
| 0-2 | sequence number, little-endian (random start, +1 per command) |
| 3-4 | MIC (filled in by encryption) |
| 5-6 | destination: lamp address, `0x8000+n` for group n, `0xFFFF` broadcast, `0x0000` connected lamp |
| 7 | opcode |
| 8-9 | `11 02` |
| 10-19 | parameters |

Nonce: `reverse(MAC)[0:4] ‖ 01 ‖ seq[0:3]` (`getSecIVM`). Encrypt bytes 5-19 and put the MIC
in 3-4.

> jadx renders `getSecIVM` as if all six MAC bytes overwrite the `01` and the first sequence byte.
> The smali shows the copy happens first, so the layout above is correct.

### Notifications (from `…1911`)

| Offset | Field |
|---|---|
| 0-2 | sequence number |
| 3-4 | source address (the app uses only byte 3) |
| 5-6 | MIC |
| 7 | opcode |
| 8-9 | `11 02` |
| 10-19 | parameters |

Nonce: `reverse(MAC)[0:3] ‖ packet[0:5]` (`getSecIVS`). Decrypt bytes 7-19 and check the MIC.

## Commands

Opcodes are bytes; Java shows them as signed (`-13` = `0xF3`). "Get" requests usually start with
`TRANSMIT_COUNT` = `0x10`.

### State (`0xF3`, `MeshController.changeStatus`)

First parameter byte selects the action:

| Sub | Params | App method |
|---|---|---|
| `01` | on/off | `callSwitch` |
| `01` | `00`, delay (u16 LE, seconds) | `callSwitchAndDelay` |
| `02` | level 0-255 | `callLevel` |
| `03` | level, on/off | `callSwitchAndLevel` |
| `04` | hue, sat | `callColor` |
| `05` | hue, sat, on/off, R, G, B | `callSwitchAndColor` |
| `06` | hue, sat, level, on/off | `callColorAndLevelAndSwitch` |
| `07` | hue, sat, level, on/off, x | `callMusicMode` |
| `09` | cct 0-100, on/off | `callSwitchAndCct` |
| `0B` | mode, step time (u16 LE), fade (0 or 255) | `callMode` |
| `0C` | `00` | `stopMode` |
| `0E` | | `shortClick` |
| `0F` | | `closeDelay` |
| `16` | mode, speed, color mode, point | `callBelt` (strips) |

Hue and saturation are bytes from the app's `ColorUtils.Rgb2Hsl`, which always computes
saturation as `(max−min)/(max+min)`. Effect step time from the speed slider:
`int((10 − speed/100·7) ** 4)`, so 81 (fast) to 10000 (slow).

Effect modes (`IDynamicMode`): 1 single color, 2 three colors, 3 seven colors, 4 random colors,
5 KFR; string lights ("bunch") 17 jump, 18 smooth, 19 random, 20 fireworks; strips ("belt")
33 sequential, 34 alternate, 35 multi-color, 36 meteor, 37 smooth, 38 jump, 39 stacking,
40 random.

### Others

| Opcode | Params | Meaning |
|---|---|---|
| `01` | | find devices (broadcast) |
| `EA` | `10`, kind, … | query; kind `F1` details (optionally + 3-byte MAC hint), `F0` name, `F2` power-on memory, `F7` one-key, `F8` heartbeat, `CC` check value |
| `DA` | `10` | device info |
| `F0` | name (9 bytes UTF-8) | set name |
| `F2` | `00` enable / `01` disable | power-on state memory |
| `F8` / `F9` | delay u16 / — | set / get close delay |
| `D8` | year u16, month, day, hour, minute, second | set time |
| `E8` | `10` | get time |
| `D7` | add/remove, group address u16 | group membership |
| `DD` | `10 01` | get groups |
| `EE` | `01`, scene, data type, state… / `00`, scene | store / delete scene on that lamp |
| `EF` | scene | call scene (sent to `0xFFFF`) |
| `C0` | `10 FF` | get stored scene IDs |
| `D9` / `E6` / `E5` | | alarms add-delete / get / alter |
| `E0` | new address u16, MAC (6) | change mesh address |
| `FE` | name ‖ password (≤ 10 bytes) | move lamp to another mesh (`setPDK`) |
| `E3` | `01` | kick out (back to default mesh) |
| `F6` | `01`/`02`, type, sub, `55` | update main/second type |
| `CC` | | set check key |

Scene state payload by data type: `1` on; `2` on, level; `3` on, level, hue, sat; `4` on, level,
cct; `5` mode, step time u16, fade.

## Notifications

| Opcode | Content |
|---|---|
| `DC` | status block for lamp `params[0]` (ignored if `params[7:10]` is all zero) |
| `DB` | status block for the source lamp |
| `EB` | query response; `params[0]` is the kind: `F1` = `F1`, main type, second type, firmware, MAC (6); `F0` = name; `F2` = `00` memory on / `01` off |
| `D4` | groups: `params[0:8]` group numbers, `FF` = empty |
| `C1` | scenes: if `params[9] == AA`, `params[0:8]` are scene IDs (0 = empty) |
| `E9` | time (same layout as `D8`) |
| `E1` | address change acknowledged |
| `E7` | alarm |

Status block (10 bytes): `address, online, data type, d0, d1, d2, d3, x, ttc, hops`. By data type:

| Type | Meaning | d0-d3 |
|---|---|---|
| 1 | on/off only | on |
| 2 | brightness | on, level |
| 3 | color | on, level, hue, sat |
| 4 | color temperature | on, level, cct |
| 5 | dynamic effect | mode, step time u16, fade |

`params[7:10]` doubles as a MAC hint: the app passes it back in the `EA 10 F1` query to pick one
lamp when several share an address.

## Device types

Main: 1 switch, 2 dimmable, 3 CCT, 4 RGB, 5 RGBW, 6 RGBWC, 8 string lights, 9 strip, 10 "power
li", 17 one-key, 18-19 switches, 20-22 sensors, 23 timer switch, 32 gateway.
Secondary: 0 default, 1 bulb, 2 ceiling, 3 strip, 4 flood, 5 ambient, 6 downlight, 7 stage,
8 panel, 9 lawn.

## Adding lamps

1. Connect to the default mesh and collect `DC` reports (send `01` to find them).
2. For each, send `EA 10 F1 <mac hint>` to get its full MAC.
3. Send `E0 <new address> <MAC>` so only that lamp changes address. The app allocates
   `0x80`-`0xFF`, then `0x00`-`0x7E`.
4. Send `FE <name ‖ password>` to each lamp, about 400 ms apart.

## Open questions

These need real hardware to settle:

* Which end of the 0-100 color temperature scale is warm.
* Whether lamps push a `DC` report after every change, or only when asked.
* What the `fade` byte of effects does exactly (the app sends 0 or 255 from a toggle).
* The order of the 4 MAC bytes in the advertisement (only matters on macOS).
* The gateway and cloud features (`xlink`) are not covered.
