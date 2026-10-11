"""Frame encoding for the Innodigym P1 Max, derived from captured VT Fit traffic.

Wire format (see PROTOCOL.md):  F5 | len (2 bytes, LE) | payload | crc (2 bytes, LE) | FA
The CRC covers F5 + len + payload, computed while len is still the unescaped total length.
Any body byte >= 0xF0 is then sent as F0, (byte & 0x0F), and len is rewritten to the on-wire length.
"""

SERVICE = "0000fff0-0000-1000-8000-00805f9b34fb"
NOTIFY_CHAR = "0000fff1-0000-1000-8000-00805f9b34fb"
WRITE_CHAR = "0000fff2-0000-1000-8000-00805f9b34fb"

HEAD, TAIL, ESC = 0xF5, 0xFA, 0xF0


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA327 if crc & 1 else crc >> 1
    return crc


def encode(payload: bytes) -> bytes:
    total = len(payload) + 6
    head = bytes([HEAD]) + total.to_bytes(2, "little")
    body = payload + crc16(head + payload).to_bytes(2, "little")
    escaped = bytearray()
    for byte in body:
        if byte >= ESC:
            escaped += bytes([ESC, byte & 0x0F])
        else:
            escaped.append(byte)
    return bytes([HEAD]) + (len(escaped) + 4).to_bytes(2, "little") + bytes(escaped) + bytes([TAIL])


def decode(wire: bytes) -> bytes:
    """Return the payload of one on-wire frame, or raise ValueError."""
    if len(wire) < 7 or wire[0] != HEAD or wire[-1] != TAIL:
        raise ValueError(f"not a frame: {wire.hex(' ')}")
    if int.from_bytes(wire[1:3], "little") != len(wire):
        raise ValueError(f"length field mismatch: {wire.hex(' ')}")
    body, i = bytearray(), 3
    while i < len(wire) - 1:
        if wire[i] == ESC:
            body.append(ESC | wire[i + 1])
            i += 2
        else:
            body.append(wire[i])
            i += 1
    payload, crc = bytes(body[:-2]), int.from_bytes(body[-2:], "little")
    head = bytes([HEAD]) + (len(payload) + 6).to_bytes(2, "little")
    if crc16(head + payload) != crc:
        raise ValueError(f"bad crc: {wire.hex(' ')}")
    return payload
