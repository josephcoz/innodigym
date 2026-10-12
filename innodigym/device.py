"""Client for the Innodigym P1 Max. Sends only commands documented in PROTOCOL.md.

Safety rule: this client never turns resistance on. Loading is done by the person, with the
button on the handle or the machine. The load command is deliberately not implemented, and the
weight and mode are never changed while the machine is loaded.
"""

import asyncio
from dataclasses import dataclass

from bleak import BleakClient
from bleak.exc import BleakError

from .ble import NOTIFY_CHAR, WRITE_CHAR, decode, encode

ACK = 0xD0
CMD_POWER = 0x05
SUB_UNLOAD = 0x02
# Sub-command that selects a mode and sets its weight in one frame.
MODES = {"standard": 0x06, "eccentric": 0x08, "chain": 0x0A, "speed": 0x0D}
# The machine only reports telemetry when asked; VT Fit asks about every 300 ms.
QUERY_TELEMETRY = bytes([0x09, 0x04])
STATE_UNLOADED, STATE_LOADED = 0x02, 0x04

# Limits the machine reports about itself in its device-info frame (2.0 and 75.0 kg).
MIN_KG = 2
HARD_MAX_KG = 75
# In eccentric mode the set weight is the force on the way back (and at rest); pulling the cable
# out is half of it. Measured from the machine's own force readings. 6 kg is the mode's minimum.
ECCENTRIC_MIN_KG = 6
# One request the machine does not answer is not a lost connection; this many in a row is.
# (2026-10-12: a single unanswered telemetry request ended a session twice.)
TELEMETRY_TRIES = 5
ACK_TRIES = 3
REPLY_SECONDS, ACK_SECONDS = 1.0, 2.0  # how long one request waits for its answer


@dataclass(frozen=True)
class Telemetry:
    """One reply to QUERY_TELEMETRY. Left value first, then right, in every pair."""

    loaded: tuple[bool, bool]
    mode: tuple[int, int]
    set_kg: tuple[float, float]
    force_kg: tuple[float, float]  # what the motor is applying right now
    reps: tuple[int, int]  # running totals; they do not reset when a set ends
    position: tuple[int, int]  # cable extension, unit unknown; near 0 at rest
    raw: bytes = b""  # the whole reply, kept so fields not decoded yet can be read from saved samples later

    @classmethod
    def parse(cls, p: bytes) -> "Telemetry":
        word = lambda i: int.from_bytes(p[i : i + 2], "big")
        return cls(
            loaded=(p[2] == STATE_LOADED, p[3] == STATE_LOADED),
            mode=(p[4], p[5]),
            set_kg=(word(8) / 10, word(10) / 10),
            force_kg=(word(12) / 10, word(14) / 10),
            reps=(word(16), word(18)),
            position=(word(22), word(24)),
            raw=bytes(p),
        )


class Machine:
    def __init__(self, device, max_kg: int = 10, on_frame=None, on_event=None):
        self._device = device
        self._client = BleakClient(device)
        self.max_kg = min(max_kg, HARD_MAX_KG)
        self._on_frame = on_frame
        self.on_event = on_event  # told, in words, about each request the machine did not answer
        self._acks: asyncio.Queue = asyncio.Queue()
        self._telemetry: asyncio.Queue = asyncio.Queue()

    async def __aenter__(self):
        await self._open()
        return self

    async def __aexit__(self, *exc):
        await self._client.disconnect()

    async def _open(self) -> None:
        await self._client.connect()
        await self._client.start_notify(NOTIFY_CHAR, self._received)

    async def reconnect(self) -> None:
        """Open the link again after it has dropped. Sends nothing to the machine."""
        try:
            await self._client.disconnect()
        except (asyncio.TimeoutError, OSError, BleakError):
            pass  # already gone
        self._client = BleakClient(self._device)
        await self._open()

    def _note(self, text: str) -> None:
        if self.on_event:
            self.on_event(text)

    def _received(self, _, data) -> None:
        raw = bytes(data)
        try:
            payload = decode(raw)
        except ValueError:
            payload = None
        if self._on_frame:
            self._on_frame(raw, payload)
        if payload and payload[0] == ACK:
            self._acks.put_nowait(payload)
        elif payload and payload[:2] == QUERY_TELEMETRY and len(payload) == 34:
            self._telemetry.put_nowait(Telemetry.parse(payload))

    async def _command(self, payload: bytes, timeout: float | None = None) -> None:
        """Write one frame and wait for the machine to acknowledge it."""
        timeout = timeout or ACK_SECONDS
        while not self._acks.empty():
            self._acks.get_nowait()
        frame = encode(payload)
        if self._on_frame:
            self._on_frame(frame, payload, sent=True)
        await self._client.write_gatt_char(WRITE_CHAR, frame, response=False)
        ack = await asyncio.wait_for(self._acks.get(), timeout)
        if ack[1:3] != payload[:2] or ack[3] != 0:
            raise RuntimeError(f"unexpected ack {ack.hex(' ')} for {payload.hex(' ')}")

    async def set_weight(self, kg: int, mode: str = "standard") -> None:
        if kg != int(kg) or not MIN_KG <= kg <= self.max_kg:
            raise ValueError(f"weight must be a whole number of kg from {MIN_KG} to {self.max_kg}")
        payload = bytes([CMD_POWER, MODES[mode]]) + (int(kg) * 10).to_bytes(2, "big")
        for attempt in range(1, ACK_TRIES + 1):
            # Checked before every send, a repeat included: the weight never changes under load.
            if any((await self.telemetry()).loaded):
                raise RuntimeError("the machine is loaded; unload it with the handle button first")
            try:
                return await self._command(payload)
            except asyncio.TimeoutError:
                self._note(f"no ack for {payload.hex(' ')} (try {attempt} of {ACK_TRIES})")
        raise asyncio.TimeoutError("the machine did not acknowledge the weight")

    async def unload(self) -> None:
        await self._command(bytes([CMD_POWER, SUB_UNLOAD]))

    async def telemetry(self, timeout: float | None = None) -> Telemetry:
        """Ask for one reading. A request the machine does not answer is asked again."""
        timeout = timeout or REPLY_SECONDS
        for attempt in range(1, TELEMETRY_TRIES + 1):
            while not self._telemetry.empty():
                self._telemetry.get_nowait()
            await self._client.write_gatt_char(WRITE_CHAR, encode(QUERY_TELEMETRY), response=False)
            try:
                return await asyncio.wait_for(self._telemetry.get(), timeout)
            except asyncio.TimeoutError:
                self._note(f"no reply to a telemetry request (try {attempt} of {TELEMETRY_TRIES})")
        raise asyncio.TimeoutError("the machine stopped answering")
