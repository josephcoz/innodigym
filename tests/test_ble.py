"""Every frame below was captured from VT Fit <-> the machine on 2026-10-10."""

import asyncio
import unittest

from innodigym.ble import decode, encode
from innodigym.device import Machine, Telemetry

CAPTURED = """
F5 0A 00 05 06 00 32 1B 12 FA
F5 0A 00 05 06 00 3C 1D 8F FA
F5 0A 00 05 06 00 5A 84 24 FA
F5 0B 00 05 06 00 64 75 F0 0C FA
F5 09 00 0C 0B F0 04 01 FA
F5 08 00 05 04 99 C2 FA
F5 08 00 05 02 EE E2 FA
F5 0A 00 05 08 00 64 05 B4 FA
F5 0A 00 05 0A 00 96 99 65 FA
F5 0A 00 05 0D 00 C8 BE 12 FA
F5 0C 00 03 01 01 00 00 01 8D 53 FA
F5 0C 00 03 01 01 00 00 00 79 3D FA
F5 1F 00 01 00 1F 00 A8 5D CB 00 02 EE 00 14 0A 15 00 00 64 00 64 00 64 00 01 00 32 D7 33 FA
F5 0F 00 09 02 00 00 00 01 00 00 00 41 95 FA
F5 09 00 0C 0B 0A 87 10 FA
F5 09 00 0E 00 F0 0C 9A FA
F5 0A 00 D0 05 06 00 0A 05 FA
F5 09 00 0C 09 03 67 56 FA
F5 09 00 0C 09 02 93 38 FA
F5 0A 00 D0 05 04 00 6F 90 FA
F5 0A 00 D0 05 02 00 8F 69 FA
F5 0A 00 D0 05 08 00 E0 25 FA
F5 0A 00 D0 05 0A 00 85 B0 FA
F5 0B 00 D0 05 0D 00 F0 00 A0 FA
F5 0A 00 D0 03 01 00 4F 3D FA
F5 0A 00 05 06 01 18 4D E2 FA
F5 0A 00 05 06 01 2C 25 5A FA
F5 0A 00 05 06 01 5E 8E 30 FA
F5 0A 00 05 06 01 CC EC 72 FA
F5 0B 00 05 06 01 F0 04 6A 8A FA
"""


class CapturedFrames(unittest.TestCase):
    def test_round_trip(self):
        frames = [bytes.fromhex(line) for line in CAPTURED.strip().splitlines()]
        self.assertEqual(len(frames), 30)
        for wire in frames:
            with self.subTest(frame=wire.hex(" ")):
                self.assertEqual(encode(decode(wire)), wire)

    def test_weight_encoding(self):
        # 30 kg and 50 kg as VT Fit sent them: tenths of a kg, big-endian, F4 escaped in the payload.
        self.assertEqual(encode(bytes([5, 6]) + (300).to_bytes(2, "big")).hex(" "), "f5 0a 00 05 06 01 2c 25 5a fa")
        self.assertEqual(encode(bytes([5, 6]) + (500).to_bytes(2, "big")).hex(" "), "f5 0b 00 05 06 01 f0 04 6a 8a fa")

    def test_telemetry(self):
        # Captured mid-set: both sides loaded at 5 kg, 13 left and 21 right reps on the counters.
        frame = Telemetry.parse(bytes.fromhex(
            "09 04 04 04 06 06 00 00 00 32 00 32 00 32 00 32 00 0d 00 15 16 12 01 89 00 02 00 13 00 00 00 35 00 00"))
        self.assertEqual(frame.loaded, (True, True))
        self.assertEqual(frame.set_kg, (5.0, 5.0))
        self.assertEqual(frame.force_kg, (5.0, 5.0))
        self.assertEqual(frame.reps, (13, 21))
        self.assertEqual(frame.position, (0x189, 2))
        self.assertEqual(frame.raw.hex(" ")[:17], "09 04 04 04 06 06")  # the whole reply is kept for the samples log
        self.assertEqual(len(frame.raw), 34)

    def test_rejects_corruption(self):
        with self.assertRaises(ValueError):
            decode(bytes.fromhex("F5 0A 00 05 06 00 33 1B 12 FA"))


class NeverLoads(unittest.TestCase):
    """The person loads the machine with the handle button. The client must never do it."""

    def test_client_has_no_load_command(self):
        self.assertFalse(hasattr(Machine, "load"))

    def test_refuses_to_change_weight_while_loaded(self):
        class LoadedMachine(Machine):
            def __init__(self):
                self.max_kg = 50

            async def telemetry(self, timeout=1.0):
                return Telemetry((True, True), (6, 6), (5.0, 5.0), (5.0, 5.0), (0, 0), (0, 0))

            async def _command(self, payload, timeout=2.0):
                raise AssertionError("sent a command while the machine was loaded")

        with self.assertRaises(RuntimeError):
            asyncio.run(LoadedMachine().set_weight(10))


if __name__ == "__main__":
    unittest.main()
