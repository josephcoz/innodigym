"""Guided workout sessions: sets the weight, counts reps, logs each set.

The runner never loads or unloads the machine. Each set starts and ends when the person presses
the handle button; the runner only watches for it.
"""

import asyncio
import datetime as dt
import functools
import json
import math
import os
import pathlib
import sys

import yaml
from bleak.exc import BleakError

from .device import ECCENTRIC_MIN_KG

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLANS = ROOT / "plans"
PICTURES = ROOT / "pictures"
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


def reps_text(low: int, high: int) -> str:
    return str(low) if low == high else f"{low}–{high}"


def effort_text(week: int) -> str:
    """How hard to push, from the plan: never to failure."""
    return "stop with 2–3 good reps left" if week == 1 else "stop with 1–2 good reps left"


def verdict_for(reps: int, low: int, high: int) -> str:
    return "top of the range" if reps >= high else "in the range" if reps >= low else "under the range"


def counted_reps(left: int, right: int, per_side: bool) -> int:
    if per_side and left and right:
        return min(left, right)
    return max(left, right)


def session_title(today: dt.date, plan: dict) -> str:
    """'Monday · Chest & Shoulders' from a plan named 'Lift A: Chest & Shoulders'."""
    return f"{today:%A} · {plan['name'].split(': ', 1)[-1]}"


@functools.cache
def picture_index() -> dict:
    path = PICTURES / "index.json"
    return json.loads(path.read_text()) if path.exists() else {}


def pictures_for(movement: str) -> list[str]:
    return picture_index().get(movement, {}).get("images", [])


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


DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def plan_for_today(schedule: dict, history: list[dict], today: dt.date,
                   start: dt.date) -> tuple[str | None, str | None, str | None]:
    """Return (today's lift, today's note, a lift from earlier this week that has no logged sets)."""
    monday = today - dt.timedelta(days=today.weekday())
    done = {row.get("key") for row in history if row["date"] >= monday.isoformat()}
    missed = None
    for offset in range(today.weekday()):
        lift = schedule.get(DAYS[offset], {}).get("lift")
        if lift and lift not in done and monday + dt.timedelta(days=offset) >= start:
            missed = lift
            break
    entry = schedule.get(DAYS[today.weekday()], {})
    return entry.get("lift"), entry.get("note"), missed


def started_today(history: list[dict], today: dt.date) -> str | None:
    """The session with sets already logged today, so a second run picks it back up."""
    keys = [row.get("key") for row in history if row["date"] == today.isoformat()]
    return keys[-1] if keys else None


def sets_done_today(history: list[dict], movement: str, today: dt.date) -> int:
    return sum(1 for row in history if row["exercise"] == movement and row["date"] == today.isoformat())


def skipped_today(path: pathlib.Path, today: dt.date) -> set[str]:
    """Exercises skipped earlier today, so a resumed session does not offer them again."""
    return {row["exercise"] for row in read_history(path) if row["date"] == today.isoformat()}


class Display:
    """Where the session shows itself: always the terminal, plus the web page when one is attached.

    `state` is everything the page needs to draw the current moment.
    """

    def __init__(self, on_change=None):
        self.state: dict = {}
        self._on_change = on_change

    def show(self, text: str | None = None, **changes) -> None:
        self.state.update(changes)
        if text is not None:
            print(text, flush=True)
        if self._on_change:
            self._on_change(self.state)


class Console:
    """Line input that does not block the Bluetooth polling loop.

    Lines come from the keyboard and, when the web page is running, from its buttons via feed().
    """

    def __init__(self, stdin: bool = True, quit_on_eof: bool = True):
        self._lines: asyncio.Queue = asyncio.Queue()
        self._buffer = b""
        self._quit_on_eof = quit_on_eof
        if stdin:
            self._fd = sys.stdin.fileno()
            asyncio.get_running_loop().add_reader(self._fd, self._on_input)

    def _on_input(self) -> None:
        chunk = os.read(self._fd, 1024)
        if not chunk:
            asyncio.get_running_loop().remove_reader(self._fd)
            if self._quit_on_eof:
                self._lines.put_nowait(None)
            return
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split(b"\n")
        for line in lines:
            self._lines.put_nowait(line.decode().strip())

    def feed(self, line: str) -> None:
        self._lines.put_nowait(line)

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
        if self._loaded:
            raise RuntimeError("the machine is loaded; unload it with the handle button first")

    def press_button(self) -> None:
        """--dry-run only: stands in for the handle button."""
        self._loaded = not self._loaded

    async def telemetry(self):
        from .device import Telemetry

        if self._loaded:
            self._polls += 1
            self._reps += self._polls % 4 == 0
        return Telemetry((self._loaded,) * 2, (6, 6), (0.0, 0.0), (0.0, 0.0), (self._reps,) * 2, (0, 0))


NO_REPS = {"count": 0, "left": 0, "right": 0, "top": False}


class Session:
    def __init__(self, machine, console: Console, display: Display, key: str, plan: dict, program: dict,
                 today: dt.date, log_path: pathlib.Path = LOG, force_kg: int | None = None):
        self.machine, self.console, self.display = machine, console, display
        self.plan, self.program = plan, program
        self.key = key
        self.today = today
        self.week = week_number(program["start_date"], today)
        self.log_path = log_path
        self.history = read_history(log_path)
        self.skip_path = log_path.with_name(log_path.stem + "-skipped.jsonl")
        self.force_kg = force_kg
        self._unsaved: dict | None = None
        self._logged: list[dict] = []  # this exercise's sets, for the page
        self._summary: list[dict] = []  # "next time" lines per finished exercise
        self._rest_end = 0.0
        self._mode_set: tuple[int | None, str] = (None, "standard")

    def show(self, text: str | None = None, **changes) -> None:
        self.display.show(text, **changes)

    def _save(self) -> None:
        if self._unsaved:
            self.log_path.parent.mkdir(exist_ok=True)
            with self.log_path.open("a") as out:
                out.write(json.dumps(self._unsaved) + "\n")
            self._unsaved = None

    async def _ask(self, text: str, kind: str) -> str:
        self.show(None, phase="ask", prompt={"text": text.strip(), "kind": kind})
        answer = await self.console.ask(text)
        self.show(None, prompt=None)
        return answer

    async def _starting_weight(self, movement: str, exercise: dict) -> int:
        if self.force_kg:
            return self.force_kg
        planned = exercise.get("weight_kg")
        if isinstance(planned, dict):  # a superset lists a weight per part
            planned = planned.get(movement.split(": ")[-1])
        kg = next_kg(self.history, movement, self.program["step_kg"]) or planned
        while not kg:
            answer = await self._ask(f"  No weight yet for {movement}. Starting weight in kg: ", "weight")
            kg = int(answer) if answer.isdigit() else None
        return kg

    def _command(self, resting: bool = False) -> tuple | None:
        """The next thing typed or clicked, as (word, value), or None.

        Keyboard: a number changes the weight (or corrects the last reps while resting), s skips
        the exercise, Enter skips the rest. The page sends "kg 28", "reps 9", "rest", "s".
        In --dry-run, Enter or "button" presses the simulated handle button.
        """
        line = self.console.pending()
        if line is None:
            return None
        line = line.strip().lower()
        if line in ("", "button") and hasattr(self.machine, "press_button"):
            self.machine.press_button()
            return None
        if line in ("", "rest"):
            return ("rest", None)
        if line == "s":
            return ("skip", None)
        word, _, value = line.partition(" ")
        if word in ("kg", "reps") and value.isdigit():
            return (word, int(value))
        if line.isdigit():
            return ("reps" if resting and self._unsaved else "kg", int(line))
        return None

    def _eccentric_kg(self, kg: int) -> int | None:
        """The number to set for an eccentric set, or None to stay in standard mode."""
        if not self.program.get("use_eccentric_mode"):
            return None
        sent = round(kg * self.program.get("eccentric_kg_factor", 1.0))
        return sent if sent >= ECCENTRIC_MIN_KG else None

    async def _wait_for_load(self, lines: list[str], announce_rest: bool) -> tuple | None:
        """Wait for the handle button, counting down any rest. Returns a command, or None once loaded."""
        loop = asyncio.get_running_loop()
        total = self.program["rest_seconds"]
        remaining = math.ceil(self._rest_end - loop.time())
        resting = remaining > 0
        if resting:
            self.show(f"    Rest {remaining} s (Enter = skip, number = correct the reps just logged; "
                      "the handle button starts the next set)" if announce_rest else None,
                      phase="rest", rest={"remaining": remaining, "total": total})
        else:
            self.show("\n".join(lines), phase="ready", rest=None)
        while True:
            if any((await self.machine.telemetry()).loaded):
                return None
            command = self._command(resting)
            if command and command[0] == "reps":
                if self._unsaved:
                    self._unsaved["reps"] = command[1]
                    self._logged[-1].update(reps=command[1], verdict=verdict_for(command[1], *self._unsaved["target"]))
                    self.show(f"    Logged as {command[1]} reps.", logged=list(self._logged))
            elif command and command[0] == "rest":
                self._rest_end = loop.time()
            elif command:
                return command
            if resting:
                left = math.ceil(self._rest_end - loop.time())
                if left <= 0:
                    resting = False
                    self.show("\n".join(lines), phase="ready", rest=None)
                elif left != remaining:
                    remaining = left
                    self.show(None, rest={"remaining": remaining, "total": total})
            await asyncio.sleep(POLL_SECONDS)

    async def _wait_unloaded(self) -> None:
        while any((await self.machine.telemetry()).loaded):
            self._command()
            await asyncio.sleep(POLL_SECONDS)

    async def _run_set(self, label: dict, kg: int, slow: bool, per_side: bool, target: tuple[int, int],
                       rest: int):
        """Run one set. Returns (kg, mode, left reps, right reps), or None to skip the exercise.

        kg is the working weight that gets logged; an eccentric set may send a scaled number.
        The weight is set first, while unloaded, so pressing the handle button during the rest
        starts the set.
        """
        low, high = target
        self._rest_end = asyncio.get_running_loop().time() + rest
        announce_rest = True
        while True:
            if any((await self.machine.telemetry()).loaded):
                self.show("  The machine is loaded. Unload it with the handle button to continue.", phase="blocked")
                await self._wait_unloaded()
            eccentric = self._eccentric_kg(kg) if slow else None
            mode, sent = ("eccentric", eccentric) if eccentric else ("standard", kg)
            try:
                await self.machine.set_weight(sent, mode)
                self._mode_set = (sent, mode)
            except ValueError as exc:
                answer = await self._ask(f"  {exc}. Weight in kg: ", "weight")
                kg = int(answer) if answer.isdigit() else kg
                continue
            except RuntimeError:
                continue  # loaded between the check and the command; wait again
            lines = []
            if slow:
                lines.append(f"  Last set, eccentric mode: {sent / 2:g} kg up, {sent} kg down. Lower over about 3 seconds."
                             if eccentric else "  Last set: lower over about 3 seconds.")
            lines.append(f"  {label['text']}  {sent} kg · aim for {reps_text(low, high)} reps"
                         + (" each side" if per_side else "") + f", {effort_text(self.week)} (not to failure)")
            lines.append("    Press the handle button to load when ready "
                         "(number = change weight, s = skip exercise, q = quit)")
            self.show(None, reps=NO_REPS, set={
                **label, "kg": sent, "working_kg": kg, "mode": mode, "slow": slow,
                "eccentric": {"up": sent / 2, "down": sent} if eccentric else None,
                # A reminder beside the rep count for any set that is not in standard mode.
                "callout": self.program.get("callouts", {}).get(mode) if mode != "standard" else None,
                "target": [low, high], "per_side": per_side, "effort": effort_text(self.week),
            })
            command = await self._wait_for_load(lines, announce_rest)
            announce_rest = False
            if command is None:
                break
            if command[0] == "kg":
                kg = command[1]
            elif command[0] == "skip":
                return None
        frame = await self.machine.telemetry()
        start, left, right, shown = frame.reps, 0, 0, None
        self.show("    Loaded. Press the handle button again when the set is done.",
                  phase="loaded", rest=None, reps=NO_REPS)
        while any(frame.loaded):
            self._command()  # q quits; anything else is ignored while under load
            await asyncio.sleep(POLL_SECONDS)
            frame = await self.machine.telemetry()
            left, right = frame.reps[0] - start[0], frame.reps[1] - start[1]
            if (left, right) != shown:
                shown = (left, right)
                count = counted_reps(left, right, per_side)
                text = f"L {left}  R {right}" if per_side else str(counted_reps(left, right, False))
                goal = "  ← top of the range, that's the set" if count >= high else ""
                self.show(f"    reps: {text} of {reps_text(low, high)}{goal}",
                          reps={"count": count, "left": left, "right": right, "top": count >= high})
        return kg, mode, left, right

    async def _back_to_standard(self) -> None:
        """Don't leave the machine in eccentric mode for whoever uses the knob next."""
        sent, mode = self._mode_set
        if mode == "standard":
            return
        try:
            await self.machine.set_weight(sent, "standard")
        except (RuntimeError, asyncio.TimeoutError, OSError, BleakError):
            self.show("  Note: the machine is still in eccentric mode.")

    def _exercise_list(self, current: int, finished: set[int]) -> list[dict]:
        return [{"name": exercise["name"],
                 "status": "done" if i in finished else "current" if i == current else "todo"}
                for i, exercise in enumerate(self.plan["exercises"])]

    async def run(self) -> None:
        exercises = self.plan["exercises"]
        finished: set[int] = set()
        self.show(f"{self.plan['name']} — week {self.week}, {self.today}",
                  title=session_title(self.today, self.plan), week=self.week, phase="starting")
        try:
            for index, exercise in enumerate(exercises):
                names = movements(exercise)
                sets, (low, high) = sets_for(exercise, self.week), exercise["reps"]
                per_side = exercise.get("per_side", False)
                self._logged = [
                    {"set": row["set"], "part": row["exercise"].split(": ")[1] if len(names) > 1 else None,
                     "reps": row["reps"], "kg": row["kg"], "verdict": ""}
                    for row in self.history
                    if row["date"] == self.today.isoformat() and row["exercise"] in names]
                self.show(f"\n{exercise['name']}: {sets} × {reps_text(low, high)}" + (" each side" if per_side else "")
                          + (f"  ({exercise['note']})" if exercise.get("note") else ""),
                          exercises=self._exercise_list(index, finished), logged=list(self._logged),
                          exercise={"name": exercise["name"], "note": exercise.get("note"), "sets": sets,
                                    "reps_text": reps_text(low, high), "per_side": per_side,
                                    "index": index + 1, "count": len(exercises),
                                    "pictures": pictures_for(names[0])})
                done = min(sets_done_today(self.history, name, self.today) for name in names)
                if done >= sets or exercise["name"] in skipped_today(self.skip_path, self.today):
                    self.show("  Already logged today." if done >= sets else "  Skipped earlier today.")
                    finished.add(index)
                    continue
                if done:
                    self.show(f"  Resuming after {done} logged set(s).")
                weights = {name: await self._starting_weight(name, exercise) for name in names}
                skipped, rest = False, 0
                for number in range(done + 1, sets + 1):
                    last = number == sets
                    slow = last and exercise.get("eccentric_last_set", False)
                    for name in names:
                        part = name.split(": ")[1] if len(names) > 1 else None
                        label = {"text": f"Set {number}/{sets}" + (f" {part}" if part else ""),
                                 "number": number, "of": sets, "part": part, "last": last,
                                 "pictures": pictures_for(name)}
                        result = await self._run_set(label, weights[name], slow, per_side, (low, high), rest)
                        rest = 0
                        if result is None:
                            skipped = True
                            break
                        self._save()
                        weights[name], mode, left, right = result
                        reps = counted_reps(left, right, per_side)
                        self._unsaved = {
                            "date": self.today.isoformat(), "key": self.key,
                            "session": self.plan["name"], "exercise": name,
                            "set": number, "sets_planned": sets, "kg": weights[name],
                            "mode": mode,
                            "reps": reps, "reps_left": left, "reps_right": right, "target": [low, high],
                        }
                        verdict = verdict_for(reps, low, high)
                        self._logged.append({"set": number, "part": part, "reps": reps, "kg": weights[name],
                                             "verdict": verdict})
                        hint = "" if reps >= low else "; type a lighter weight at the next prompt if it was a grind"
                        self.show(f"    Logged {reps} reps at {weights[name]} kg ({verdict}{hint}).",
                                  logged=list(self._logged))
                    if skipped:
                        break
                    rest = 0 if last else self.program["rest_seconds"]
                self._save()
                finished.add(index)
                if skipped:
                    self.skip_path.parent.mkdir(exist_ok=True)
                    with self.skip_path.open("a") as out:
                        out.write(json.dumps({"date": self.today.isoformat(), "exercise": exercise["name"]}) + "\n")
                elif not self.force_kg:
                    # Read back what was saved, so sets logged before a resume count too.
                    saved = read_history(self.log_path)
                    lines = []
                    for name in names:
                        ahead = next_kg(saved, name, self.program["step_kg"])
                        lines.append(f"Next time: {ahead} kg, every set hit {high}." if ahead > weights[name]
                                     else f"Next time: {ahead} kg again, until every set reaches {high}.")
                    self._summary.append({"exercise": exercise["name"], "lines": lines})
                    self.show("\n".join(f"  {line}" for line in lines), summary=list(self._summary))
            self.show("\nSession complete.", phase="done", rest=None,
                      exercises=self._exercise_list(-1, finished))
        finally:
            self._save()
            await self._back_to_standard()


async def choose(program: dict, history: list[dict], today: dt.date, console: Console,
                 display: Display) -> str | None:
    """Pick today's session from the schedule, offering a missed one or a manual choice."""
    names = {key: load_yaml(f"lift_{key}")["name"] for key in "abc"}
    resume = started_today(history, today)
    if resume:
        display.show(f"{today:%A}. Picking {names[resume]} back up.")
        return resume
    lift, note, missed = plan_for_today(program["schedule"], history, today, program["start_date"])
    if lift:
        display.show(f"{today:%A}. Today is {names[lift]}.")
        return lift
    display.show(f"{today:%A}. {note or 'Nothing scheduled.'}", phase="choose",
                 prompt={"kind": "choose", "note": note or "Nothing scheduled.", "missed": missed, "options": names})
    if missed:
        answer = await console.ask(f"{names[missed]} hasn't been done this week. Enter to do it now, or a/b/c, or q: ")
        key = answer.lower() if answer.lower() in ("a", "b", "c") else missed
    else:
        answer = await console.ask("To lift anyway type a, b or c (Enter to exit): ")
        key = answer.lower() if answer.lower() in ("a", "b", "c") else None
    display.show(None, prompt=None)
    return key


async def main(key: str | None, dry_run: bool, test_kg: int | None = None, terminal: bool = False,
               open_browser: bool = True) -> None:
    program = load_yaml("program")
    today = dt.date.today()
    web = None
    if terminal:
        console, display = Console(), Display()
    else:
        import webbrowser

        from .web import WebApp

        # Buttons on the page feed the same console the keyboard does.
        console = Console(stdin=sys.stdin.isatty(), quit_on_eof=False)
        web = WebApp(console, dry_run=dry_run, port=program.get("port", 8765))
        display = Display(on_change=web.publish)
        url = await web.start()
        print(f"Workout app: {url}\n(Ctrl-C here, or End session on the page, stops it.)")
        if open_browser:
            webbrowser.open(url)
    display.show(None, phase="starting", title=f"{today:%A}", dry_run=dry_run, test_kg=test_kg)
    log_path = ROOT / "logs" / "dry-run.jsonl" if dry_run else LOG
    if test_kg:
        # A try-out on the real machine: every set at one light weight, short rests, and a
        # throwaway log so it never affects real weights or today's progress.
        log_path = ROOT / "logs" / "test.jsonl"
        for stale in (log_path, log_path.with_name("test-skipped.jsonl")):
            stale.unlink(missing_ok=True)
        program = {**program, "rest_seconds": 10}
        display.show(f"TEST RUN: every set at {test_kg} kg, nothing counts toward your real log.")
    try:
        key = key or await choose(program, read_history(log_path), today, console, display)
        if key is None:
            display.show(None, phase="stopped", message="No session today.")
            return
        plan = load_yaml(f"lift_{key}")
        display.show(None, title=session_title(today, plan))
        if dry_run:
            machine = FakeMachine(program["max_kg"])
        else:
            from .cli import find
            from .device import Machine

            display.show("Looking for the machine…", phase="connecting")
            machine = Machine(await find(program["device"], 8.0), max_kg=program["max_kg"])
        async with machine:
            await Session(machine, console, display, key, plan, program, today, log_path, test_kg).run()
    except Quit:
        display.show("\nStopped. Sets finished so far are saved. "
                     "If the machine is still loaded, unload it with the handle button.",
                     phase="stopped", message="Stopped. Sets finished so far are saved. Run workout again "
                                              "today to pick up where you left off.")
    except asyncio.CancelledError:  # Ctrl-C in the terminal
        display.show(None, phase="stopped", message="Stopped. Sets finished so far are saved. Run workout "
                                                    "again today to pick up where you left off.")
        raise
    except SystemExit:
        # cli.find() exits when the machine is not advertising.
        display.show("Could not find the machine. Check it is on and in range, and that VT Fit is closed.",
                     phase="error", message="Could not find the machine. Check it is on and in range, "
                                            "and that VT Fit is closed on the Mac and your phone.")
    except (asyncio.TimeoutError, OSError, BleakError) as exc:
        display.show(f"Lost the connection to the machine ({exc or type(exc).__name__}). Sets finished so far are saved.",
                     phase="error", message="Lost the connection to the machine. Sets finished so far are "
                                            "saved. Run workout again to pick up where you left off.")
    finally:
        if web:
            await web.stop()
