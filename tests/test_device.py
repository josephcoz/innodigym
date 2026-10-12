"""The client against a link that drops things: unanswered requests, missing acks, a reconnect."""

import asyncio
import unittest
from unittest import mock

from innodigym import device
from innodigym.ble import decode, encode
from innodigym.device import ACK_TRIES, QUERY_TELEMETRY, TELEMETRY_TRIES, Machine

SET_10_KG = bytes([0x05, 0x06, 0x00, 0x64])


class FakeLink:
    """Stands in for the Bluetooth link. Answers as the machine does, unless told to drop some."""

    def __init__(self, _device):
        self.drop_replies = self.drop_acks = 0
        self.loaded = False
        self.load_after_command = False  # the handle button pressed just after a command arrives
        self.written: list[bytes] = []
        self._notify = None

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def start_notify(self, _char, callback):
        self._notify = callback

    async def write_gatt_char(self, _char, frame, response=False):
        payload = decode(frame)
        self.written.append(payload)
        if payload == QUERY_TELEMETRY:
            if self.drop_replies:
                self.drop_replies -= 1
                return
            state = device.STATE_LOADED if self.loaded else device.STATE_UNLOADED
            self._notify(None, encode(QUERY_TELEMETRY + bytes([state, state]) + bytes(30)))
            return
        self.loaded = self.loaded or self.load_after_command
        if self.drop_acks:
            self.drop_acks -= 1
            return
        self._notify(None, encode(bytes([device.ACK]) + payload[:2] + b"\x00"))


class DroppedReplies(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for name, value in (("BleakClient", FakeLink), ("REPLY_SECONDS", 0.01), ("ACK_SECONDS", 0.01)):
            patcher = mock.patch.object(device, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.noted = []
        self.machine = await Machine("P1 MAX", max_kg=50, on_event=self.noted.append).__aenter__()
        self.link = self.machine._client

    async def test_an_unanswered_request_is_asked_again(self):
        self.link.drop_replies = 2  # 2026-10-12: one of these ended the session, twice
        frame = await self.machine.telemetry()
        self.assertEqual(frame.loaded, (False, False))
        self.assertEqual(self.link.written, [QUERY_TELEMETRY] * 3)
        self.assertEqual(len(self.noted), 2)  # each one is reported, for the errors log

    async def test_a_machine_that_never_answers_is_given_up_on(self):
        self.link.drop_replies = 1000
        with self.assertRaises(asyncio.TimeoutError):
            await self.machine.telemetry()
        self.assertEqual(len(self.link.written), TELEMETRY_TRIES)

    async def test_a_weight_with_no_ack_is_sent_again_after_checking_it_is_still_unloaded(self):
        self.link.drop_acks = 1
        await self.machine.set_weight(10)
        self.assertEqual(self.link.written, [QUERY_TELEMETRY, SET_10_KG, QUERY_TELEMETRY, SET_10_KG])

    async def test_a_weight_is_not_sent_again_once_the_machine_is_loaded(self):
        self.link.drop_acks, self.link.load_after_command = 1, True
        with self.assertRaises(RuntimeError):
            await self.machine.set_weight(10)
        self.assertEqual(self.link.written.count(SET_10_KG), 1)

    async def test_a_weight_never_acknowledged_is_given_up_on(self):
        self.link.drop_acks = 1000
        with self.assertRaises(asyncio.TimeoutError):
            await self.machine.set_weight(10)
        self.assertEqual(self.link.written.count(SET_10_KG), ACK_TRIES)

    async def test_reconnecting_opens_a_new_link_and_sends_nothing(self):
        await self.machine.reconnect()
        self.assertIsNot(self.machine._client, self.link)
        self.assertEqual(self.machine._client.written, [])
        self.assertEqual((await self.machine.telemetry()).loaded, (False, False))  # and it is listening again


if __name__ == "__main__":
    unittest.main()
