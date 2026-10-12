"""Try-it mode for guests: pick an exercise, the weight is set light, the page counts the reps.

No session, no log, no timers. As everywhere else the program never loads the machine: the guest
presses the handle button, and the weight is only ever set while the machine is unloaded.
"""

import asyncio
import sys
import traceback

from .device import MIN_KG
from .workout import (LINK_ERRORS, POLL_SECONDS, ROOT, Console, Display, FakeMachine, PoseTracker, Quit, Watcher,
                      keep_awake, load_yaml, note_error, pictures_for, poses_for)

TITLE = "Try the machine"


def catalog() -> dict:
    """The exercises on offer, each with its photos and cable poses, and how far − / + may go."""
    plan = load_yaml("demo")
    exercises = [{**entry, "note": entry.get("note"), "pictures": pictures_for(entry["movement"]),
                  "poses": poses_for(entry["movement"])} for entry in plan["exercises"]]
    return {"max_kg": plan["max_kg"], "exercises": exercises}


class Demo(Watcher):
    def __init__(self, machine, console: Console, display: Display, plan: dict, errors_path):
        super().__init__(machine, console, display, errors_path)
        self.plan = plan

    def _command(self) -> tuple | None:
        """The next click, as (word, value), or None. The page sends "pick 3", "kg 12", "back".

        In --dry-run, Enter or "button" presses the simulated handle button.
        """
        line = self.console.pending()
        if line is None:
            return None
        line = line.strip().lower()
        if line in ("", "button") and hasattr(self.machine, "press_button"):
            self.machine.press_button()
            return None
        word, _, value = line.partition(" ")
        if word in ("pick", "kg") and value.isdigit():
            return (word, int(value))
        return ("back", None) if line == "back" else None

    async def run(self) -> None:
        while True:
            index = await self._gallery()
            await self._exercise(index, self.plan["exercises"][index])

    async def _gallery(self) -> int:
        self.show("\nPick an exercise on the page (q = end the demo).", phase="gallery", exercise=None, reps=None,
                  last=None)
        while True:
            await self._telemetry()  # nothing to read, but a dropped link is found and reopened now, not mid-lift
            command = self._command()
            if command and command[0] == "pick" and command[1] < len(self.plan["exercises"]):
                return command[1]
            await asyncio.sleep(POLL_SECONDS)

    async def _wait_for_load(self):
        """Wait for the handle button. Returns the first loaded reading, or a click to act on."""
        while True:
            frame = await self._telemetry()
            if any(frame.loaded):
                return frame
            command = self._command()
            if command and command[0] in ("back", "kg"):
                return command
            await asyncio.sleep(POLL_SECONDS)

    async def _exercise(self, index: int, entry: dict) -> None:
        """One exercise for as many goes as the guest likes, until they go back to the gallery."""
        kg, last, unanswered = entry["kg"], None, 0
        while True:
            exercise = {**entry, "index": index, "kg": kg}
            if any((await self._telemetry()).loaded):
                self.show("  The machine is loaded. Unload it with the handle button.", phase="demo_blocked",
                          exercise=exercise)
                while any((await self._telemetry()).loaded):
                    self._command()  # q quits; nothing else is acted on while it is loaded
                    await asyncio.sleep(POLL_SECONDS)
            try:
                await self.machine.set_weight(kg, "standard")
            except RuntimeError:
                continue  # loaded between the check and the command; wait again
            except LINK_ERRORS:
                unanswered += 1
                if unanswered >= 3:
                    raise
                await self._telemetry()  # opens the link again if it has dropped
                continue
            self.show(f"  {entry['name']}: {kg} kg. Press the handle button to load.", phase="demo_ready",
                      exercise=exercise, reps=None, last=last)
            got = await self._wait_for_load()
            if isinstance(got, tuple):
                if got[0] == "back":
                    return
                kg = min(max(got[1], MIN_KG), self.plan["max_kg"])
                continue
            last = await self._count(entry, got)

    async def _count(self, entry: dict, frame) -> int:
        """Count reps from the moment of loading until the handle button is pressed again."""
        start, count = frame.reps, 0
        tracker = PoseTracker(entry["poses"]["start"])
        pose = tracker.update(max(frame.position))
        self.show("    Loaded. Press the handle button again when done.", phase="demo_loaded", last=None,
                  reps={"count": 0, "pose": pose})
        while any(frame.loaded):
            self._command()  # q quits; the weight and the exercise stay as they are under load
            await asyncio.sleep(POLL_SECONDS)
            frame = await self._telemetry()
            # Never backwards, so the count holds even if the machine's total were to restart.
            counted = max(count, frame.reps[0] - start[0], frame.reps[1] - start[1])
            now = tracker.update(max(frame.position), rep_counted=counted > 0)
            if (counted, now) != (count, pose):
                text = f"    reps: {counted}" if counted != count else None
                count, pose = counted, now
                self.show(text, reps={"count": count, "pose": pose})
        return count


async def main(dry_run: bool, open_browser: bool = True) -> None:
    import webbrowser

    from .web import WebApp

    program, plan = load_yaml("program"), catalog()
    awake = keep_awake() if program.get("keep_screen_on", True) else None
    errors = ROOT / "logs" / "errors.log"
    console = Console(stdin=sys.stdin.isatty(), quit_on_eof=False)
    web = WebApp(console, dry_run=dry_run, port=program.get("port", 8765), page="demo.html")
    display = Display(on_change=web.publish)
    url = await web.start()
    print(f"Demo: {url}\n(Ctrl-C here, or End demo on the page, stops it.)")
    if open_browser:
        webbrowser.open(url)
    display.show(None, phase="starting", title=TITLE, dry_run=dry_run, demo=plan)
    ended = "Demo ended. If the machine is still loaded, unload it with the handle button."
    try:
        if dry_run:
            machine = FakeMachine(plan["max_kg"])
        else:
            from .cli import find
            from .device import Machine

            display.show("Looking for the machine…", phase="connecting")
            # The demo's ceiling is the client's too: it refuses anything heavier, whatever asks.
            machine = Machine(await find(program["device"], 8.0), max_kg=plan["max_kg"])
        async with machine:
            demo = Demo(machine, console, display, plan, errors)
            machine.on_event = demo.note
            await demo.run()
    except Quit:
        display.show(f"\n{ended}", phase="stopped", message=ended)
    except asyncio.CancelledError:  # Ctrl-C in the terminal
        display.show(None, phase="stopped", message=ended)
        raise
    except SystemExit:
        # cli.find() exits when the machine is not advertising.
        display.show("Could not find the machine. Check it is on and in range, and that VT Fit is closed.",
                     phase="error", message="Could not find the machine. Check it is on and in range, "
                                            "and that VT Fit is closed on the Mac and your phone.")
    except LINK_ERRORS as exc:
        note_error(errors, f"demo gave up on the machine: {exc!r}")
        display.show(f"Lost the connection to the machine ({exc or type(exc).__name__}).",
                     phase="error", message="Lost the connection to the machine. Run workout demo again.")
    except Exception:
        note_error(errors, "unexpected error in the demo\n" + traceback.format_exc())
        traceback.print_exc()
        display.show(None, phase="error", message="The demo hit an error and stopped. Run workout demo again. "
                                                  "The details are in logs/errors.log.")
    finally:
        await web.stop()
        if awake:
            awake.terminate()
