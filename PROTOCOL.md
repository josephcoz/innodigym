# Innodigym P1 Max — Bluetooth protocol notes

Everything here was observed on Joe's own machine. Status tags: **observed** (seen directly),
**inferred** (reasoned from evidence), **unknown**.

## Device

- Advertised name: `P1 MAX` (observed 2026-10-10). On this Mac its CoreBluetooth address is
  `49EB9912-B3B3-E0A5-D020-E2B732F5FA28` (this ID is specific to this Mac).
- Advertised services: `FFF0`, `180D`. Manufacturer data: company `0x912f`, bytes `001f00a85dcb`.
- MTU after connect: 185.

## GATT table (observed)

| Service | Characteristic | Properties | Notes |
|---|---|---|---|
| `FFF0` | `FFF1` | notify | machine → client |
| `FFF0` | `FFF2` | write-without-response | client → machine |
| `FFF0` | `FFF3` | read | ASCII `WLT3266_R22_V227.02.21\0` (BLE module / firmware string) |

`180D` (Heart Rate) is advertised but did not appear in the discovered services.

## Frame format (observed; 25 captured frames round-trip in `tests/test_ble.py`)

`F5 | len (2 bytes LE) | payload | crc (2 bytes LE) | FA`

- `len` is the total frame length.
- CRC-16, reflected polynomial `0xA327`, init `0xFFFF`, no final XOR, over `F5 + len + payload`.
- Escaping: after the CRC is computed, any body byte >= `F0` is sent as `F0, byte & 0x0F`, and
  `len` is rewritten to the on-wire length. Seen in both CRC bytes and payload bytes
  (50 kg = `01 F4` is sent as `01 F0 04`).

## Client -> machine (written to `FFF2`)

| Payload | Meaning | Status |
|---|---|---|
| `0C 0B` | Query volume; VT Fit sends it ~1 s after connect | observed; replayed by our script |
| `05 06 hh ll` | Standard mode, weight = value / 10 kg (`00 32` = 5 kg) | observed; replayed by our script |
| `05 08 hh ll` | Eccentric mode. The weight is the force on the way back and at rest; pulling out is half of it | observed; sent by our script; halving measured from telemetry |
| `05 0A hh ll` | Chain mode with weight | observed |
| `05 0D hh ll` | Speed mode with weight | observed |
| `05 04` | Load (resistance on) | observed. **Never send**: the person loads with the handle button (see README, Safety) |
| `05 02` | Unload | observed; sent by our script and acknowledged |
| `09 04` | Request one telemetry frame | **inferred**, not seen from VT Fit (its log omits it). Joe approved trying it on 2026-10-10; the machine answers each request with one `09 04` frame |
| `03 01 01 00 00 uu` | Unit setting, `uu` 1 = lb, 0 = kg | observed. Settings command: do not send |

Weight is a big-endian 16-bit count of 0.1 kg (observed from 5 kg up to 50 kg: 30 kg = `01 2C`,
50 kg = `01 F4`). The client accepts 2 to 75 kg, the range the machine reports about itself.

The weight is **per cable** (confirmed by Joe, 2026-10-10): 75 kg is the most one cable gives, so
150 kg with both in use. A bar at "26" is 52 kg in total.

## Machine -> client (notified on `FFF1`)

| Payload | Meaning | Status |
|---|---|---|
| `D0 cc ss 00` | Ack for command `cc ss` | observed |
| `0C 0B vv` | Volume (`0A` = 10, matches the app setting) | observed |
| `0E 00` | Follows the volume reply; meaning unknown | observed |
| `0C 09 03` / `0C 09 02` | Loaded / unloaded by the handle button | observed (timing matches Joe's button press) |
| `09 02 00 00 00 01 00 00 00` | Status, every ~15 s while VT Fit is connected (probably polled too) | observed; fields unknown |
| `09 04` + 32 bytes | Telemetry, one per request (layout below) | observed |
| `01 00 1F 00 A8 5D CB 00 02 EE 00 14 0A 15 ...` | Device info on connect: type `1F` (31), id `A8 5D CB`, `02EE` = 75.0 kg max, `0014` = 2.0 kg min | observed; field meanings inferred |

## Telemetry frame (`09 04`, 34-byte payload; offsets into the payload)

| Offset | Field | Status |
|---|---|---|
| 2, 3 | Left / right state: `02` unloaded, `04` loaded | observed |
| 4, 5 | Left / right mode (`06` = standard, `08` = eccentric) | observed for both |
| 8-9, 10-11 | Left / right set weight, 0.1 kg, big-endian | observed |
| 12-13, 14-15 | Left / right force the motor is applying now, 0.1 kg | observed: steady 10.0 in standard; in eccentric at "10" it reads 5.0 while the cable is pulled out and 10.0 on the way back |
| 16-17, 18-19 | Left / right rep count, running total that does not reset per set | observed: +3 left, +5 right matched Joe's reps; again +2 / +3 from our own script |
| 20, 21 | Left / right per-rep value (about `12`-`18` hex), meaning unknown | unknown |
| 22-23, 24-25 | Left / right cable position, near 0 at rest, rising as the cable is pulled out | inferred. The workout page's photo follows this value, so a real session is what confirms it |
| 26-29 | Left / right speed magnitude (or power) | inferred |
| 30-33 | Left / right signed velocity: negative while the cable is pulled out, positive on the way back | inferred from position changes |

VT Fit polls about every 300 ms. The stream stopped the instant VT Fit quit while our script
still held the connection, which is how we know it is polled rather than pushed.

During a workout every telemetry reply under load is saved whole, as hex, in `logs/samples/`
(one file a day, one line a set). The fields above marked inferred or unknown can therefore be
decoded from real sets later, without having to collect the data again.

## Behaviour

- **No handshake is needed for commands** (observed 2026-10-10): our script connected, sent the
  volume query and a set-weight frame with nothing before them, and the machine answered both.
- The device-info frame and the 15 s heartbeat appear only with VT Fit, so VT Fit sends at least
  one request that its log does not show. Our script got neither in 35 s.
- VT Fit does not log telemetry frames or its telemetry requests. They were captured by attaching
  our script to the machine while VT Fit was connected (`cli.py monitor --attach`); two apps on
  the same Mac both receive the notifications.
- PacketLogger (installed in /Applications) captured no packets on macOS 26.7 even as root.
- Subscribing to `FFF1` and sending nothing for 20 s produced no notifications.
- **A telemetry request can go unanswered** (observed 2026-10-12, twice in about 40 minutes of
  polling, both times as a set was ending; the Mac's Bluetooth log shows the request written and
  the link still up). Whether unloading while the cable is still moving causes it is unknown.
  The client asks again up to five times, then reopens the link; `logs/errors.log` records each.

## The two motors, and VT Fit's "bench" option

Looked into on 2026-10-12, after eccentric sets with the long bar felt uneven side to side.

- **Each motor follows its own cable** (observed, from the samples of 2026-10-12). Telemetry
  reports a force per side, and in eccentric mode each side switches between half and full on
  its own. With the bar, the two sides were applying different forces in 52 of 280 polls on
  eccentric sets (19%) against 14 of 363 on standard sets (4%).
- **VT Fit has no mode that ties the sides together** (inferred from the app's bundle, not from
  the wire). Its text and code name four force modes (Standard, Eccentric, Chain, Speed) and
  these settings: Bench Press Protect, Smart load off, Handle mode, Adjustable after startup,
  unit, volume, broadcast. Nothing about syncing, linking or balancing.
- **"Bench Press Protect"** (`wotui` in the app's settings; inferred from the bundle) is a
  safety release worked out in the app: "Tilt long rod, automatic Load-Off", "only effective when
  connecting to the app". The code has `caculatWoTui` and `checkWoTuiSafe` beside the one
  power-control sender, so it most likely watches the two cable positions and sends the unload
  command `05 02`. Not yet watched on the wire: the tilt it reacts to is unknown.
- Telemetry bytes 6 and 7 were `00 00` in every sample of 2026-10-12, in both modes. Unknown.
- Still to do, with the machine: listen (`cli.py monitor --attach`) while VT Fit runs a bench
  exercise with Bench Press Protect on and the bar is tilted, and look through the machine's own
  menu for a bar or two-sided setting.

## Never send

The load command `05 04`, and any weight or mode change while the machine reports loaded: only
the person turns resistance on.

Firmware/OTA commands (the app's `0xD1/0xD3/0xD5/0xD7` family) and any limit/config command,
including the unit setting above.
