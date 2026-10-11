"""Guided workout sessions: sets the weight, loads, counts reps, logs each set."""

import asyncio
import datetime as dt
import json
import os
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLANS = ROOT / "plans"
LOG = ROOT / "logs" / "sessions.jsonl"
POLL_SECONDS = 0.3


class Quit(Exception):
    pass


def load_yaml(name: str) -> dict:
    return yaml.safe_load((PLANS / f"{name}.yaml").read_text())


def week_number(start: dt.date, today: dt.date) -> int:
    return max(1, (today - start).days // 7 + 1)


def sets_for(exercise: dict, week: int) -> int:
    if week >= 2 and "sets_from_week_2" in exercise:
        return exercise["sets_from_week_2"]
    return exercise["sets"]


def movements(exercise: dict) -> list[str]:
    """A superset is run as its parts in turn, each with its own weight history."""
    parts = exercise.get("superset")
    return [f"{exercise['name']}: {part}" for part in parts] if parts else [exercise["name"]]


def counted_reps(left: int, right: int, per_side: bool) -> int:
    if per_side and left and right:
        return min(left, right)
    return max(left, right)


def read_history(path: pathlib.Path = LOG) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def next_kg(history: list[dict], movement: str, step_kg: int) -> int | None:
    """Weight for the next session: last time's, plus a step if every planned set hit the top."""
    rows = [row for row in history if row["exercise"] == movement]
    if not rows:
        return None
    latest = [row for row in rows if row["date"] == max(row["date"] for row in rows)]
    kg = latest[-1]["kg"]
    done_all = len(latest) >= latest[-1]["sets_planned"]
    if done_all and all(row["reps"] >= row["target"][1] for row in latest):
        return kg + step_kg
    return kg


class Console:
    """Line input that does not block the Bluetooth polling loop."""

    def __init__(self):
        self._lines: asyncio.Queue = asyncio.Queue()
        self._buffer = b""
        self._fd = sys.stdin.fileno()
        asyncio.get_running_loop().add_reader(self._fd, self._on_input)

    def _on_input(self) -> None:
        chunk = os.read(self._fd, 1024)
        if not chunk:
            asyncio.get_running_loop().remove_reader(self._fd)
            self._lines.put_nowait(None)
            return
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split(b"\n")
        for line in lines:
            self._lines.put_nowait(line.decode().strip())

    def pending(self) -> str | None:
        """A line the user has already typed, or None."""
        if self._lines.empty():
            return None
        line = self._lines.get_nowait()
        if line is None or line.lower() == "q":
            raise Quit
        return line

    async def ask(self, prompt: str) -> str:
        print(prompt, end="", flush=True)
        line = await self._lines.get()
        if line is None or line.lower() == "q":
            raise Quit
        return line


class FakeMachine:
    """Stands in for the machine in --dry-run: counts a rep every few polls while loaded."""

    def __init__(self, max_kg: int):
        self.max_kg = max_kg
        self._loaded = False
        self._reps = 0
        self._polls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def set_weight(self, kg: int, mode: str = "standard") -> None:
        if not 2 <= kg <= self.max_kg:
            raise ValueError(f"weight must be a whole number of kg from 2 to {self.max_kg}")

    async def load(self) -> None:
        self._loaded = True

    async def unload(self) -> None:
        self._loaded = False

    async def telemetry(self):
        from .device import Telemetry

        if self._loaded:
            self._polls += 1
            self._reps += self._polls % 4 == 0
        return Telemetry((self._loaded,) * 2, (6, 6), (0.0, 0.0), (self._reps,) * 2, (0, 0))


class Session:
    def __init__(self, machine, console: Console, plan: dict, program: dict, today: dt.date,
                 log_path: pathlib.Path = LOG):
        self.machine, self.console, self.plan, self.program = machine, console, plan, program
        self.today = today
        self.week = week_number(program["start_date"], today)
        self.log_path = log_path
        self.history = read_history(log_path)
        self._unsaved: dict | None = None

    def _save(self) -> None:
        if self._unsaved:
            self.log_path.parent.mkdir(exist_ok=True)
            with self.log_path.open("a") as out:
                out.write(json.dumps(self._unsaved) + "\n")
            self._unsaved = None

    async def _starting_weight(self, movement: str, exercise: dict) -> int:
        kg = next_kg(self.history, movement, self.program["step_kg"]) or exercise.get("weight_kg")
        while not kg:
            answer = await self.console.ask(f"  No weight yet for {movement}. Starting weight in kg: ")
            kg = int(answer) if answer.isdigit() else None
        return kg

    async def _wait_to_load(self) -> str:
        """Return 'handle' if the handle button loaded the machine, else the line the user typed."""
        while True:
            if any((await self.machine.telemetry()).loaded):
                return "handle"
            line = self.console.pending()
            if line is not None:
                return line
            await asyncio.sleep(POLL_SECONDS)

    async def _run_set(self, label: str, kg: int, mode: str, per_side: bool):
        """Run one set. Returns (kg used, left reps, right reps), or None to skip the exercise."""
        while True:
            try:
                await self.machine.set_weight(kg, mode)
            except ValueError as exc:
                answer = await self.console.ask(f"  {exc}. Weight in kg: ")
                kg = int(answer) if answer.isdigit() else kg
                continue
            print(f"  {label}  {kg} kg — Enter or handle button to load "
                  "(number = change weight, s = skip exercise, q = quit)")
            command = await self._wait_to_load()
            if command.isdigit():
                kg = int(command)
                continue
            if command.lower() == "s":
                return None
            break
        if command != "handle":
            await self.machine.load()
        try:
            for _ in range(10):  # the loaded flag can lag the load command by a poll or two
                frame = await self.machine.telemetry()
                if any(frame.loaded):
                    break
                await asyncio.sleep(POLL_SECONDS)
            start, left, right, shown = frame.reps, 0, 0, None
            print("    Loaded. Enter or handle button when the set is done.")
            while any(frame.loaded) and self.console.pending() is None:
                await asyncio.sleep(POLL_SECONDS)
                frame = await self.machine.telemetry()
                left, right = frame.reps[0] - start[0], frame.reps[1] - start[1]
                if (left, right) != shown:
                    shown = (left, right)
                    text = f"L {left}  R {right}" if per_side else str(counted_reps(left, right, False))
                    print(f"    reps: {text}", flush=True)
        finally:
            await self._ensure_unloaded()
        return kg, left, right

    async def _ensure_unloaded(self) -> None:
        try:
            if not any((await self.machine.telemetry()).loaded):
                return  # the handle button already unloaded it
        except asyncio.TimeoutError:
            pass  # no status reply: send the unload regardless
        await self.machine.unload()

    async def _rest(self, seconds: int) -> None:
        print(f"    Rest {seconds} s (Enter = skip, number = correct the reps just logged)")
        for _ in range(seconds):
            line = self.console.pending()
            if line is not None:
                if line.isdigit() and self._unsaved:
                    self._unsaved["reps"] = int(line)
                    print(f"    Logged as {line} reps.")
                    continue
                break
            await asyncio.sleep(1)

    async def run(self) -> None:
        print(f"{self.plan['name']} — week {self.week}, {self.today}")
        mode_for_last = "eccentric" if self.program.get("use_eccentric_mode") else "standard"
        try:
            for exercise in self.plan["exercises"]:
                names = movements(exercise)
                sets, (low, high) = sets_for(exercise, self.week), exercise["reps"]
                per_side = exercise.get("per_side", False)
                target = f"{low}" if low == high else f"{low}–{high}"
                print(f"\n{exercise['name']}: {sets} × {target}" + (" each side" if per_side else "")
                      + (f"  ({exercise['note']})" if exercise.get("note") else ""))
                weights = {name: await self._starting_weight(name, exercise) for name in names}
                skipped = False
                for number in range(1, sets + 1):
                    last = number == sets
                    slow = last and exercise.get("eccentric_last_set", False)
                    for name in names:
                        label = f"Set {number}/{sets}" + (f" {name.split(': ')[1]}" if len(names) > 1 else "")
                        if slow:
                            print("  Last set: lower over about 3 seconds.")
                        result = await self._run_set(label, weights[name], mode_for_last if slow else "standard", per_side)
                        if result is None:
                            skipped = True
                            break
                        self._save()
                        weights[name], left, right = result
                        reps = counted_reps(left, right, per_side)
                        self._unsaved = {
                            "date": self.today.isoformat(), "session": self.plan["name"], "exercise": name,
                            "set": number, "sets_planned": sets, "kg": weights[name],
                            "mode": mode_for_last if slow else "standard",
                            "reps": reps, "reps_left": left, "reps_right": right, "target": [low, high],
                        }
                        print(f"    Logged {reps} reps at {weights[name]} kg.")
                    if skipped:
                        break
                    if not last:
                        await self._rest(self.program["rest_seconds"])
                self._save()
            print("\nSession complete.")
        finally:
            self._save()


async def main(key: str, dry_run: bool) -> None:
    program, plan = load_yaml("program"), load_yaml(f"lift_{key}")
    console = Console()
    today = dt.date.today()
    if dry_run:
        machine = FakeMachine(program["max_kg"])
        log_path = ROOT / "logs" / "dry-run.jsonl"
    else:
        from .cli import find
        from .device import Machine

        machine = Machine(await find(program["device"], 8.0), max_kg=program["max_kg"])
        log_path = LOG
    try:
        async with machine:
            await Session(machine, console, plan, program, today, log_path).run()
    except Quit:
        print("\nStopped. Sets finished so far are saved.")
