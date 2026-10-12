"""The guests' try-it mode: what is on offer, and one demo driven the way its page drives it."""

import asyncio
import pathlib
import tempfile
import unittest
from unittest import mock

from innodigym import workout
from innodigym.demo import Demo, catalog
from innodigym.web import line_for
from innodigym.workout import PICTURES, Console, Display, FakeMachine


class Catalog(unittest.TestCase):
    plan = catalog()

    def test_every_exercise_has_its_two_photos_and_a_cable_to_follow(self):
        self.assertEqual(len(self.plan["exercises"]), 22)
        for entry in self.plan["exercises"]:
            with self.subTest(entry["name"]):
                self.assertEqual(len(entry["pictures"]), 2)
                for picture in entry["pictures"]:
                    self.assertTrue((PICTURES / picture).exists(), picture)
                self.assertIn(entry["poses"]["start"], ("short", "long"))  # on the machine, so reps can be counted
                self.assertNotEqual(entry["poses"]["short"], entry["poses"]["long"])

    def test_no_exercise_is_offered_twice(self):
        for field in ("movement", "name"):
            values = [entry[field] for entry in self.plan["exercises"]]
            self.assertEqual(len(values), len(set(values)), field)

    def test_nothing_pulls_sideways_or_down(self):
        # The machine is not fastened down and its cables come from the floor: the plans' rule, here too.
        banned = ("seated row", "pulldown", "pushdown", "face pull", "reverse crunch", "cable crunch")
        for entry in self.plan["exercises"]:
            for text in (entry["name"], entry["movement"]):
                self.assertFalse(any(word in text.lower() for word in banned), text)

    def test_the_long_bar_exercises_come_first_as_one_group(self):
        bar = [entry["equipment"] == "Long bar" for entry in self.plan["exercises"]]
        self.assertEqual(bar, sorted(bar, reverse=True))

    def test_every_weight_is_light(self):
        self.assertLessEqual(self.plan["max_kg"], 20)
        for entry in self.plan["exercises"]:
            # an empty barbell at most: 10 kg a side on the long bar, about 10 lb on a handle
            limit = 10 if entry["equipment"] == "Long bar" else 5
            self.assertTrue(2 <= entry["kg"] <= limit, entry["name"])
            self.assertIn(entry["equipment"], ("Long bar", "Two handles", "One handle"))


class Actions(unittest.TestCase):
    def test_picking_is_for_the_gallery_and_going_back_is_for_an_unloaded_machine(self):
        self.assertEqual(line_for("pick", 3, "gallery", False), "pick 3")
        self.assertEqual(line_for("back", None, "demo_ready", False), "back")
        for phase in ("demo_ready", "demo_loaded", "demo_blocked", "ready"):
            self.assertIsNone(line_for("pick", 3, phase, False), phase)
        for phase in ("demo_loaded", "demo_blocked", "gallery", "loaded"):
            self.assertIsNone(line_for("back", None, phase, False), phase)
        self.assertIsNone(line_for("pick", "3", "gallery", False))
        self.assertIsNone(line_for("pick", -1, "gallery", False))

    def test_nothing_can_load_the_machine(self):
        for action in ("load", "unload", "start", "power", "button"):
            for phase in ("gallery", "demo_ready", "demo_loaded", "demo_blocked"):
                self.assertIsNone(line_for(action, None, phase, False), (action, phase))


class DemoOnThePage(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        patcher = mock.patch.object(workout, "POLL_SECONDS", 0.005)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("innodigym.demo.POLL_SECONDS", 0.005)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("builtins.print")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.plan = catalog()
        self.machine = FakeMachine(self.plan["max_kg"])
        self.sent = []  # every weight the machine was asked to set
        set_weight = self.machine.set_weight

        async def record(kg, mode="standard"):
            await set_weight(kg, mode)
            self.sent.append((kg, mode))

        self.machine.set_weight = record
        self.console, self.display = Console(stdin=False), Display()
        errors = pathlib.Path(self.folder.name) / "errors.log"
        self.run_task = asyncio.create_task(Demo(self.machine, self.console, self.display, self.plan, errors).run())
        self.addAsyncCleanup(self.stop)
        await self.until(lambda s: s.get("phase") == "gallery")

    async def stop(self):
        self.run_task.cancel()
        await asyncio.gather(self.run_task, return_exceptions=True)

    def pick(self, name):
        self.console.feed(f"pick {[entry['name'] for entry in self.plan['exercises']].index(name)}")

    async def until(self, check, seconds=3.0):
        for _ in range(int(seconds / 0.005)):
            if self.run_task.done():
                self.run_task.result()
            if check(self.display.state):
                return
            await asyncio.sleep(0.005)
        self.fail(f"timed out in phase {self.display.state.get('phase')}")

    async def test_pick_lift_count_and_back(self):
        self.pick("Flat bench press")
        await self.until(lambda s: s["phase"] == "demo_ready")
        state = self.display.state
        self.assertEqual((state["exercise"]["name"], state["exercise"]["kg"]), ("Flat bench press", 10))
        self.assertEqual(self.sent, [(10, "standard")])  # set while unloaded, and never loaded by us
        self.assertIsNone(state["last"])

        self.machine.press_button()  # the guest presses the handle button
        await self.until(lambda s: s["phase"] == "demo_loaded" and s["reps"]["count"] >= 3)
        self.assertIn(self.display.state["reps"]["pose"], ("short", "long"))
        self.machine.press_button()
        await self.until(lambda s: s["phase"] == "demo_ready")
        first = self.display.state["last"]
        self.assertGreaterEqual(first, 3)  # the count stays up after unloading

        self.machine.press_button()  # a second go starts again from nothing
        await self.until(lambda s: s["phase"] == "demo_loaded")
        self.assertEqual(self.display.state["reps"]["count"], 0)
        await self.until(lambda s: s["reps"]["count"] >= 1)
        self.machine.press_button()
        await self.until(lambda s: s["phase"] == "demo_ready")
        self.assertLess(self.display.state["last"], first + 3)  # not carried on from the first go

        self.console.feed("back")
        await self.until(lambda s: s["phase"] == "gallery")
        self.pick("Lateral raise")
        await self.until(lambda s: s["phase"] == "demo_ready")
        self.assertEqual((self.display.state["exercise"]["name"], self.sent[-1]), ("Lateral raise", (3, "standard")))
        self.assertEqual(sorted(path.name for path in pathlib.Path(self.folder.name).iterdir()), [])  # nothing is logged

    async def test_the_weight_moves_a_little_and_goes_back_to_light_next_time(self):
        self.pick("Bar curl")
        await self.until(lambda s: s["phase"] == "demo_ready")
        for line, kg in (("kg 6", 6), ("kg 99", self.plan["max_kg"]), ("kg 1", 2)):
            self.console.feed(line)
            await self.until(lambda s: s["exercise"]["kg"] == kg)
            self.assertEqual(self.sent[-1], (kg, "standard"))
        self.console.feed("back")
        await self.until(lambda s: s["phase"] == "gallery")
        self.pick("Bar curl")
        await self.until(lambda s: s["phase"] == "demo_ready")
        self.assertEqual(self.display.state["exercise"]["kg"], 5)

    async def test_nothing_changes_while_the_machine_is_loaded(self):
        self.pick("Flat bench press")
        await self.until(lambda s: s["phase"] == "demo_ready")
        self.machine.press_button()
        await self.until(lambda s: s["phase"] == "demo_loaded")
        before = list(self.sent)
        for line in ("kg 15", "back", "pick 3"):
            self.console.feed(line)
        await asyncio.sleep(0.05)
        state = self.display.state
        self.assertEqual((state["phase"], state["exercise"]["name"], state["exercise"]["kg"]),
                         ("demo_loaded", "Flat bench press", 10))
        self.assertEqual(self.sent, before)

    async def test_an_exercise_picked_with_the_machine_loaded_waits_for_it_to_be_unloaded(self):
        self.machine.press_button()
        self.pick("Squat")
        await self.until(lambda s: s["phase"] == "demo_blocked")
        await asyncio.sleep(0.05)
        self.assertEqual(self.sent, [])
        self.machine.press_button()
        await self.until(lambda s: s["phase"] == "demo_ready")
        self.assertEqual(self.sent, [(10, "standard")])


if __name__ == "__main__":
    unittest.main()
