"""The page's requests, and a whole session driven the way the page drives it."""

import asyncio
import datetime as dt
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

from innodigym import workout
from innodigym.web import WebApp, line_for
from innodigym.workout import Console, Display, FakeMachine, Session

PROGRAM = {"start_date": dt.date(2026, 10, 12), "step_kg": 2, "rest_seconds": 60, "max_kg": 50,
           "use_eccentric_mode": True, "eccentric_kg_factor": 1.0,
           "callouts": {"eccentric": {"title": "Eccentric set", "cue": "Up fast, 3 seconds down"}}}
TIMED_PLAN = {"name": "Lift T: Test", "exercises": [
    {"name": "Bicycle crunches", "sets": 2, "timed_seconds": 1, "note": "As many good reps as you can"},
]}
PLAN = {"name": "Lift T: Test", "exercises": [
    {"name": "Bent-over reverse fly", "sets": 2, "reps": [2, 3], "weight_kg": 10},
    {"name": "Bar curls", "sets": 1, "reps": [2, 3], "weight_kg": 8, "eccentric_last_set": True},
]}
TODAY = dt.date(2026, 10, 12)


class Actions(unittest.TestCase):
    def test_buttons_become_console_lines(self):
        self.assertEqual(line_for("weight", 28, "ready", False), "kg 28")
        self.assertEqual(line_for("correct_reps", 9, "rest", False), "reps 9")
        self.assertEqual(line_for("skip_exercise", None, "ready", False), "s")
        self.assertEqual(line_for("skip_rest", None, "rest", False), "rest")
        self.assertEqual(line_for("quit", None, "loaded", False), "q")
        self.assertEqual(line_for("choose", "b", "choose", False), "b")
        self.assertEqual(line_for("choose", "none", "choose", False), "")

    def test_nothing_can_load_the_machine(self):
        for action in ("load", "unload", "start", "power", "button"):
            self.assertIsNone(line_for(action, None, "ready", False), action)

    def test_simulated_button_only_in_dry_run(self):
        self.assertEqual(line_for("button", None, "ready", True), "button")

    def test_end_set_here_needs_the_machine_unloaded(self):
        for phase in ("ready", "rest", "paused"):
            self.assertEqual(line_for("end_set", None, phase, False), "e", phase)
        for phase in ("loaded", "blocked", "timed", "timed_ready", "ask", "done"):
            self.assertIsNone(line_for("end_set", None, phase, False), phase)

    def test_timed_rounds(self):
        self.assertEqual(line_for("start_timer", None, "timed_ready", False), "start")
        self.assertEqual(line_for("start_timer", None, "rest", False), "start")
        self.assertIsNone(line_for("start_timer", None, "loaded", False))
        self.assertEqual(line_for("answer", 120, "ask", False, asking="reps"), "120")
        self.assertIsNone(line_for("answer", 120, "ask", False, asking="weight"))  # 120 kg is no weight

    def test_bad_values_are_refused(self):
        self.assertIsNone(line_for("weight", 500, "ready", False))
        self.assertIsNone(line_for("weight", "28", "ready", False))
        self.assertIsNone(line_for("weight", True, "ready", False))
        self.assertIsNone(line_for("choose", "b", "ready", False))  # only while choosing
        self.assertIsNone(line_for("answer", 20, "ready", False))  # only while asked


class Requests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.console = Console(stdin=False)
        self.app = WebApp(self.console, dry_run=False, port=0)
        self.client = TestClient(TestServer(self.app.application()))
        await self.client.start_server()
        self.app.port = self.client.port
        self.app.publish({"phase": "ready"})

    async def asyncTearDown(self):
        await self.client.close()

    async def post(self, body, token=None, **headers):
        token = self.app.token if token is None else token
        response = await self.client.post(f"/command?t={token}", json=body, headers=headers)
        return response.status

    async def test_accepts_a_known_action_with_the_token(self):
        self.assertEqual(await self.post({"action": "weight", "value": 28}), 200)
        self.assertEqual(self.console.pending(), "kg 28")

    async def test_refuses_without_the_token(self):
        self.assertEqual(await self.post({"action": "skip_rest"}, token="wrong"), 403)
        self.assertEqual((await self.client.get("/events")).status, 403)

    async def test_refuses_another_site(self):
        self.assertEqual(await self.post({"action": "skip_rest"}, Origin="https://example.com"), 403)

    async def test_refuses_unknown_actions(self):
        self.assertEqual(await self.post({"action": "load"}), 400)
        self.assertEqual(await self.post({"action": "button"}), 400)  # not a dry run
        self.assertIsNone(self.console.pending())

    async def test_serves_the_page_and_pictures(self):
        self.assertEqual((await self.client.get("/")).status, 200)
        self.assertEqual((await self.client.get("/static/app.js")).status, 200)
        self.assertEqual((await self.client.get("/pictures/index.json")).status, 200)

    async def test_serves_the_spoken_phrases(self):
        reply = await self.client.get("/sounds/ja.mp3")
        self.assertEqual((reply.status, reply.content_type), (200, "audio/mpeg"))
        self.assertEqual((await self.client.get("/sounds/mi.mp3")).status, 404)  # no approved clip, nothing served


class RestartingMachine(FakeMachine):
    """A machine whose rep total starts again from zero each time it is loaded."""

    def press_button(self) -> None:
        super().press_button()
        if self._loaded:
            self._reps = 0


class FlakyMachine(FakeMachine):
    """A machine that leaves the next `silent` requests unanswered, as a dropped link does."""

    silent = 0
    reconnects = 0

    async def telemetry(self):
        if self.silent:
            self.silent -= 1
            raise asyncio.TimeoutError("the machine stopped answering")
        return await super().telemetry()

    async def reconnect(self) -> None:
        self.reconnects += 1


class SessionOnThePage(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        patcher = mock.patch.object(workout, "POLL_SECONDS", 0.005)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.log = pathlib.Path(self.folder.name) / "sessions.jsonl"
        self.machine = FakeMachine(50)
        self.console = Console(stdin=False)
        self.display = Display()

    def session(self, plan=PLAN, today=TODAY):
        with mock.patch("builtins.print"):
            return Session(self.machine, self.console, self.display, "t", plan, PROGRAM, today, self.log)

    async def until(self, check, seconds=3.0):
        for _ in range(int(seconds / 0.005)):
            if check(self.display.state):
                return
            await asyncio.sleep(0.005)
        self.fail(f"timed out in phase {self.display.state.get('phase')}")

    async def do_set(self, reps):
        self.machine.press_button()
        await self.until(lambda s: s["phase"] == "loaded" and s["reps"]["count"] >= reps)
        self.machine.press_button()

    async def test_sets_rest_correction_and_summary(self):
        with mock.patch("builtins.print"):
            run = asyncio.create_task(self.session().run())
            await self.until(lambda s: s.get("phase") == "ready")
            state = self.display.state
            self.assertEqual(state["title"], "Monday · Test")
            # The page hears which phrase it will be from the start, while its sound can still be fetched.
            self.assertEqual(state["praise"]["audio"]["file"], "ja.mp3")
            self.assertEqual((state["set"]["number"], state["set"]["of"], state["set"]["kg"]), (1, 2, 10))
            self.assertIsNone(state["set"]["callout"])  # a standard set has no reminder
            self.assertEqual(state["exercise"]["index"], 1)

            await self.do_set(2)
            await self.until(lambda s: s["phase"] == "rest" and s["logged"])
            self.assertGreater(self.display.state["rest"]["remaining"], 50)
            self.console.feed("reps 3")
            await self.until(lambda s: s["logged"][-1]["reps"] == 3)
            self.assertEqual(self.display.state["logged"][-1]["verdict"], "top of the range")
            self.console.feed("kg 11")
            await self.until(lambda s: s["set"]["kg"] == 11)

            await self.do_set(3)  # the handle button during the rest starts the next set
            # the exercise is finished: the rest before the next one runs with that one already up
            await self.until(lambda s: s["exercise"]["index"] == 2 and s["phase"] == "rest")
            state = self.display.state
            self.assertGreater(state["rest"]["remaining"], 50)
            self.assertEqual((state["exercise"]["name"], state["set"]["number"], state["logged"]), ("Bar curls", 1, []))
            self.console.feed("rest")
            await self.until(lambda s: s["phase"] == "ready")
            state = self.display.state
            self.assertEqual(state["set"]["mode"], "eccentric")
            self.assertEqual(state["set"]["eccentric"], {"up": 4.0, "down": 8})
            self.assertEqual(state["set"]["callout"], {"title": "Eccentric set", "cue": "Up fast, 3 seconds down"})
            self.assertIn("Next time", state["summary"][0]["lines"][0])

            await self.do_set(2)
            await asyncio.wait_for(run, 3)  # and no rest after the last exercise: straight to the end
        self.assertEqual(self.display.state["phase"], "done")
        self.assertEqual(self.display.state["praise"], workout.praise_list()[0])  # a first session: the first phrase
        # and one note from the analysis: the reverse fly hit the top of its range on both sets
        self.assertEqual(self.display.state["insight"]["kind"], "moving_up")
        self.assertEqual(self.display.state["insight"]["movement"], "Bent-over reverse fly")
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([(row["exercise"], row["set"], row["kg"], row["mode"]) for row in rows],
                         [("Bent-over reverse fly", 1, 10, "standard"), ("Bent-over reverse fly", 2, 11, "standard"),
                          ("Bar curls", 1, 8, "eccentric")])
        self.assertEqual(rows[0]["reps"], 3)

        # what cannot be worked out afterwards is recorded with each set
        first, second = rows[0], rows[1]
        self.assertEqual(len(first["rep_times"]["left"]), first["reps_left"])  # one moment per rep counted
        self.assertEqual(first["rep_times"]["left"], sorted(first["rep_times"]["left"]))
        self.assertLessEqual(first["started_at"], first["ended_at"])
        self.assertEqual((first["pauses"], first["loaded_seconds"] >= 0), (0, True))
        self.assertNotIn("gap_seconds", first)  # nothing came before it
        self.assertGreaterEqual(second["gap_seconds"], 0)  # the rest actually taken
        samples = [json.loads(line) for line in workout.samples_path(self.log, TODAY).read_text().splitlines()]
        self.assertEqual([(s["exercise"], s["set"]) for s in samples], [(r["exercise"], r["set"]) for r in rows])
        self.assertGreater(len(samples[0]["samples"]), first["reps_left"])  # every poll under load, not just the reps

    async def test_stopping_and_resuming_keeps_the_place(self):
        with mock.patch("builtins.print"):
            run = asyncio.create_task(self.session().run())
            await self.until(lambda s: s.get("phase") == "ready")
            await self.do_set(2)
            await self.until(lambda s: s["phase"] == "rest")
            self.console.feed("q")
            with self.assertRaises(workout.Quit):
                await asyncio.wait_for(run, 3)

            self.machine, self.console, self.display = FakeMachine(50), Console(stdin=False), Display()
            run = asyncio.create_task(self.session().run())
            await self.until(lambda s: s.get("phase") == "ready")
            state = self.display.state
            self.assertEqual((state["exercise"]["name"], state["set"]["number"]), ("Bent-over reverse fly", 2))
            self.assertEqual(len(state["logged"]), 1)  # the earlier set shows on the page

            self.console.feed("s")  # skip the rest of this exercise
            await self.until(lambda s: s["exercise"]["index"] == 2 and s["phase"] == "ready")
            self.console.feed("q")
            with self.assertRaises(workout.Quit):
                await asyncio.wait_for(run, 3)

            self.machine, self.console, self.display = FakeMachine(50), Console(stdin=False), Display()
            run = asyncio.create_task(self.session().run())
            await self.until(lambda s: s.get("phase") == "ready")
            self.assertEqual(self.display.state["exercise"]["name"], "Bar curls")  # the skip was remembered
            run.cancel()

    async def test_unloading_short_of_the_range_pauses_the_set(self):
        for machine in (FakeMachine(50), RestartingMachine(50)):
            with self.subTest(type(machine).__name__), mock.patch("builtins.print"):
                self.machine, self.console, self.display = machine, Console(stdin=False), Display()
                self.log.unlink(missing_ok=True)
                run = asyncio.create_task(self.session().run())
                await self.until(lambda s: s.get("phase") == "ready")
                await self.do_set(1)  # the range is 2-3: one rep and a slipped grip
                await self.until(lambda s: s["phase"] == "paused")
                paused_at = self.display.state["reps"]["count"]
                self.assertEqual(paused_at, 1)
                self.assertFalse(self.display.state["logged"])
                with mock.patch.object(self.machine, "set_weight", side_effect=AssertionError("changed mid-set")):
                    self.console.feed("kg 30")
                    self.console.feed("s")
                    await asyncio.sleep(0.05)
                self.assertEqual((self.display.state["phase"], self.display.state["set"]["kg"]), ("paused", 10))

                seen = []  # the count shown under load, until the set is logged
                self.display._on_change = lambda s: (seen.append(s["reps"]["count"])
                                                     if s["phase"] == "loaded" and not s["logged"] else None)
                await self.do_set(3)  # the handle button again: carry on from where it was
                await self.until(lambda s: s["phase"] == "rest" and s["logged"])
                self.assertGreaterEqual(min(seen), paused_at)
                self.assertEqual(seen, sorted(seen))
                self.assertEqual(self.display.state["logged"][-1]["reps"], seen[-1])
                self.assertFalse(self.display.state["logged"][-1]["ended_early"])
                run.cancel()
                await asyncio.gather(run, return_exceptions=True)
                rows = [json.loads(line) for line in self.log.read_text().splitlines()]
                self.assertEqual([(r["set"], r["reps"], "ended_early" in r) for r in rows], [(1, seen[-1], False)])
                self.assertEqual((rows[0]["pauses"], len(rows[0]["rep_times"]["left"])), (1, seen[-1]))

    async def test_end_set_here_partway_and_before_starting(self):
        with mock.patch("builtins.print"):
            run = asyncio.create_task(self.session().run())
            await self.until(lambda s: s.get("phase") == "ready")
            await self.do_set(1)
            await self.until(lambda s: s["phase"] == "paused")
            self.console.feed("e")  # can't finish this one
            await self.until(lambda s: s["phase"] == "rest" and s["logged"])
            last = self.display.state["logged"][-1]
            self.assertEqual((last["reps"], last["ended_early"], last["verdict"]), (1, True, "ended early"))
            self.console.feed("reps 3")  # a correction does not make it a top-of-range set
            await self.until(lambda s: s["logged"][-1]["reps"] == 3)
            self.assertEqual(self.display.state["logged"][-1]["verdict"], "ended early")

            self.console.feed("e")  # not doing the second set at all
            await self.until(lambda s: s["exercise"]["index"] == 2 and s["phase"] == "ready")
            self.console.feed("q")
            with self.assertRaises(workout.Quit):
                await asyncio.wait_for(run, 3)
            rows = [json.loads(line) for line in self.log.read_text().splitlines()]
            self.assertEqual([(r["exercise"], r["set"], r["reps"], r.get("ended_early")) for r in rows],
                             [("Bent-over reverse fly", 1, 3, True), ("Bent-over reverse fly", 2, 0, True)])
            self.assertEqual(workout.next_kg(rows, "Bent-over reverse fly", 2), 10)
            self.assertEqual((rows[0]["pauses"], "started_at" in rows[1]), (1, False))  # the second was never loaded

            # run again: both sets count as done, so it picks up at the next exercise
            self.machine, self.console, self.display = FakeMachine(50), Console(stdin=False), Display()
            run = asyncio.create_task(self.session().run())
            await self.until(lambda s: s.get("phase") == "ready")
            self.assertEqual(self.display.state["exercise"]["name"], "Bar curls")
            run.cancel()

    async def test_the_photo_follows_the_cable(self):
        with mock.patch("builtins.print"):
            run = asyncio.create_task(self.session().run())
            await self.until(lambda s: s.get("phase") == "ready")
            self.assertEqual(self.display.state["set"]["poses"]["start"], "short")
            seen = []
            self.display._on_change = lambda s: seen.append(s["reps"].get("pose")) if s.get("phase") == "loaded" else None
            await self.do_set(3)
            await self.until(lambda s: s["phase"] == "rest")
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)  # let it save on the way out
        changes = [pose for i, pose in enumerate(seen) if i == 0 or pose != seen[i - 1]]
        self.assertEqual(changes[0], "short")  # opens on the start pose
        self.assertGreaterEqual(changes.count("long"), 2)  # then out and back with each rep
        self.assertEqual(json.loads(self.log.read_text().splitlines()[0])["travel"], 300)  # kept for next time

    async def test_timed_rounds_off_the_machine(self):
        with mock.patch("builtins.print"):
            run = asyncio.create_task(self.session(TIMED_PLAN).run())
            await self.until(lambda s: s.get("phase") == "timed_ready")
            state = self.display.state
            self.assertTrue(state["set"]["timed"])
            self.assertIsNone(state["set"]["beat"])
            with mock.patch.object(self.machine, "set_weight", side_effect=AssertionError("machine touched")):
                self.console.feed("start")
                await self.until(lambda s: s["phase"] == "timed")
                await self.until(lambda s: s["phase"] == "ask" and s["prompt"]["kind"] == "reps")
                self.console.feed("24")
                await self.until(lambda s: s["phase"] == "rest" and s["logged"])
                self.console.feed("q")
                with self.assertRaises(workout.Quit):
                    await asyncio.wait_for(run, 3)

            # later the same day: picks up at round 2
            self.machine, self.console, self.display = FakeMachine(50), Console(stdin=False), Display()
            run = asyncio.create_task(self.session(TIMED_PLAN).run())
            await self.until(lambda s: s.get("phase") == "timed_ready")
            self.assertEqual(self.display.state["set"]["number"], 2)
            self.console.feed("start")
            await self.until(lambda s: s["phase"] == "ask")
            self.console.feed("21")
            await asyncio.wait_for(run, 3)
            self.assertEqual(self.display.state["phase"], "done")

            # two days later: last session's counts are the numbers to beat
            self.machine, self.console, self.display = FakeMachine(50), Console(stdin=False), Display()
            run = asyncio.create_task(self.session(TIMED_PLAN, TODAY + dt.timedelta(days=2)).run())
            await self.until(lambda s: s.get("phase") == "timed_ready")
            self.assertEqual(self.display.state["exercise"]["previous"], [24, 21])
            self.assertEqual(self.display.state["set"]["beat"], 24)
            run.cancel()
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([(row["set"], row["reps"], row["mode"]) for row in rows], [(1, 24, "timed"), (2, 21, "timed")])
        self.assertTrue(all(row["started_at"] <= row["ended_at"] for row in rows))

    async def lose_the_machine_at(self, reps, silent):
        for name, value in (("RECONNECT_EVERY", 0.005), ("RECONNECT_SECONDS", 0.05)):
            patcher = mock.patch.object(workout, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.machine = FlakyMachine(50)
        run = asyncio.create_task(self.session().run())
        await self.until(lambda s: s.get("phase") == "ready")
        self.machine.press_button()
        await self.until(lambda s: s["phase"] == "loaded" and s["reps"]["count"] >= reps)
        self.machine.silent = silent
        return run

    def rows(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    async def test_a_machine_that_comes_back_carries_the_set_on(self):
        with mock.patch("builtins.print"):
            run = await self.lose_the_machine_at(1, silent=2)
            await self.until(lambda s: s.get("link") == "lost")
            self.assertEqual((self.display.state["phase"], self.display.state["reps"]["count"]), ("loaded", 1))
            await self.until(lambda s: s.get("link") is None and s["reps"]["count"] >= 3)
            self.machine.press_button()
            await self.until(lambda s: s["phase"] == "rest" and s["logged"])
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)
        self.assertEqual(self.machine.reconnects, 2)
        self.assertEqual([(row["set"], row["reps"] >= 3, "interrupted" in row) for row in self.rows()], [(1, True, False)])
        noted = self.log.with_name("errors.log").read_text()
        self.assertIn("lost the machine", noted)
        self.assertIn("Bent-over reverse fly, Set 1/2, phase loaded", noted)  # where it was when it happened
        self.assertIn("reconnected", noted)

    async def test_a_machine_that_stays_gone_keeps_a_set_that_reached_its_range(self):
        with mock.patch("builtins.print"):
            run = await self.lose_the_machine_at(2, silent=10_000)
            await asyncio.wait({run}, timeout=3)
        self.assertIsInstance(run.exception(), asyncio.TimeoutError)
        self.assertIsNone(self.display.state["link"])
        self.assertEqual([(row["set"], row["reps"], row["interrupted"]) for row in self.rows()], [(1, 2, True)])
        self.assertEqual(len(workout.samples_path(self.log, TODAY).read_text().splitlines()), 1)

    async def test_a_machine_that_stays_gone_short_of_the_range_leaves_the_set_to_do(self):
        with mock.patch("builtins.print"):
            run = await self.lose_the_machine_at(1, silent=10_000)
            await asyncio.wait({run}, timeout=3)
        self.assertIsInstance(run.exception(), asyncio.TimeoutError)
        self.assertEqual(self.rows(), [])  # so the next run offers set 1 again
        self.assertEqual(len(workout.samples_path(self.log, TODAY).read_text().splitlines()), 1)  # what was seen is kept

    async def test_weight_is_never_changed_while_loaded(self):
        with mock.patch("builtins.print"):
            run = asyncio.create_task(self.session().run())
            await self.until(lambda s: s.get("phase") == "ready")
            self.machine.press_button()
            await self.until(lambda s: s["phase"] == "loaded")
            with mock.patch.object(self.machine, "set_weight", side_effect=AssertionError("set while loaded")):
                self.console.feed("kg 30")
                await asyncio.sleep(0.05)
            self.assertEqual(self.display.state["set"]["kg"], 10)
            run.cancel()


if __name__ == "__main__":
    unittest.main()
