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
import subprocess
import sys
import traceback
from dataclasses import dataclass

import yaml
from bleak.exc import BleakError

from .device import ECCENTRIC_MIN_KG

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLANS = ROOT / "plans"
PICTURES = ROOT / "pictures"
SOUNDS = ROOT / "sounds"
LOG = ROOT / "logs" / "sessions.jsonl"
POLL_SECONDS = 0.3
# What a dropped Bluetooth link looks like from here. The machine is given this long to come back.
LINK_ERRORS = (asyncio.TimeoutError, OSError, BleakError)
RECONNECT_SECONDS, RECONNECT_EVERY = 30, 2


class Quit(Exception):
    pass


def load_yaml(name: str) -> dict:
    return yaml.safe_load((PLANS / f"{name}.yaml").read_text(encoding="utf-8"))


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


def early_text(reps: int) -> str:
    """How a set closed with End set here is described: not done at all, or cut short."""
    return "skipped" if reps == 0 else "ended early"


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


def poses_for(movement: str) -> dict | None:
    """Which photo shows the cable short, which long, and where the exercise starts.

    None for anything done off the machine.
    """
    entry = picture_index().get(movement, {})
    cable = entry.get("cable")
    if not cable:
        return None
    return {"short": entry["images"][cable["short"]], "long": entry["images"][cable["long"]],
            "start": cable["start"]}


@functools.cache
def praise_list() -> list[dict]:
    return load_yaml("praise")["phrases"]


def praise_for(history: list[dict], today: dt.date) -> dict:
    """The "great job" for today's session: the same one all day, the next one each new day."""
    earlier = {row["date"] for row in history if row["date"] < today.isoformat()}
    phrases = praise_list()
    return phrases[len(earlier) % len(phrases)]


def praise_text(praise: dict) -> str:
    return (f'{praise["text"]} ({praise["say"]}) — {praise["language"]}: "{praise["meaning"]}"'
            + (f', {praise["note"]}' if praise.get("note") else ""))


def time_now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def clock_text(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


def note_error(path: pathlib.Path, text: str) -> None:
    """Keep a line about something that went wrong, for working out why afterwards."""
    path.parent.mkdir(exist_ok=True)
    with path.open("a") as out:
        out.write(f"{time_now()} {text}\n")


def keep_awake() -> subprocess.Popen | None:
    """Keep the Mac's screen on for as long as this program runs.

    caffeinate ships with macOS. -w ties it to this process, so it goes when the workout does,
    however that ends.
    """
    try:
        return subprocess.Popen(["/usr/bin/caffeinate", "-d", "-i", "-w", str(os.getpid())])
    except OSError:
        return None  # not a Mac: the session runs all the same


class PoseTracker:
    """Picks the photo that matches where the cable is, switching about halfway through a rep.

    The cable's real range is only known after a full rep, so until the machine counts one the
    tracker leans on how far the cable travelled last session (or a typical distance).
    """

    JITTER = 40  # cable movement below this is just holding still
    TYPICAL_TRAVEL = 250

    def __init__(self, start: str, expected_travel: int | None = None):
        self.pose = self._start = start
        self._expected = 0.8 * expected_travel if expected_travel else self.TYPICAL_TRAVEL
        self._low: int | None = None
        self._high: int | None = None

    @property
    def travel(self) -> int:
        return 0 if self._low is None else self._high - self._low

    def update(self, position: int, rep_counted: bool = False) -> str:
        if self._low is None:
            self._low = self._high = position
        self._low, self._high = min(self._low, position), max(self._high, position)
        if rep_counted:
            self._expected = 0  # a whole rep has been seen: trust the real range from here on
        if self.travel < self.JITTER:
            return self.pose
        span = max(self.travel, self._expected)
        bottom = self._high - span if self._start == "long" else self._low
        where = (position - bottom) / span
        if where >= 0.6:
            self.pose = "long"
        elif where <= 0.4:
            self.pose = "short"
        return self.pose


def expected_travel(history: list[dict], movement: str) -> int | None:
    """How far the cable moved the last time this movement was logged (a set cut short does not say)."""
    travels = [row["travel"] for row in history
               if row["exercise"] == movement and row.get("travel") and not row.get("ended_early")]
    return travels[-1] if travels else None


def last_session_reps(history: list[dict], movement: str, today: dt.date) -> list[int]:
    """Reps per round from the most recent earlier day, as the numbers to beat."""
    rows = [row for row in history if row["exercise"] == movement and row["date"] < today.isoformat()]
    if not rows:
        return []
    latest = max(row["date"] for row in rows)
    return [row["reps"] for row in rows if row["date"] == latest]


def read_history(path: pathlib.Path = LOG) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def next_kg(history: list[dict], movement: str, step_kg: int) -> int | None:
    """Weight for the next session: last time's, plus a step if every planned set hit the top.

    A set closed with End set here never counts as hitting the top, whatever reps it shows.
    """
    rows = [row for row in history if row["exercise"] == movement]
    if not rows:
        return None
    latest = [row for row in rows if row["date"] == max(row["date"] for row in rows)]
    kg = latest[-1]["kg"]
    done_all = len(latest) >= latest[-1]["sets_planned"]
    if done_all and all(row["reps"] >= row["target"][1] and not row.get("ended_early") for row in latest):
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


def samples_path(log_path: pathlib.Path, today: dt.date) -> pathlib.Path:
    """Where a day's raw machine replies go: one file a day, beside the log they belong to."""
    return log_path.parent / "samples" / f"{log_path.stem}-{today.isoformat()}.jsonl"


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

    async def reconnect(self) -> None:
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
        cable = (0, 150, 300, 150)[self._polls % 4] if self._loaded else 0  # out and back each rep
        return Telemetry((self._loaded,) * 2, (6, 6), (0.0, 0.0), (0.0, 0.0), (self._reps,) * 2, (cable,) * 2)


NO_REPS = {"count": 0, "left": 0, "right": 0, "top": False}


@dataclass
class SetResult:
    """How one set on the machine went. kg is the working weight, which may have been changed."""

    kg: int
    mode: str
    left: int = 0
    right: int = 0
    travel: int = 0
    ended_early: bool = False  # closed with End set here, before the low end of the rep range
    # What cannot be worked out afterwards. Empty for a set that was never loaded.
    started_at: str | None = None  # when the machine loaded
    ended_at: str | None = None  # when it unloaded for the last time
    loaded_seconds: float = 0.0  # time under load, pauses left out
    pauses: int = 0
    gap_seconds: int | None = None  # since the previous set ended: the rest actually taken
    rep_times: dict | None = None  # seconds after loading at which each rep was counted, left and right
    samples: list | None = None  # [seconds after loading, the machine's reply as hex] for every poll under load
    failure: Exception | None = None  # the machine went mid-set and did not come back; the count stops there

    def timing(self) -> dict:
        """The fields above that go in the set's log row."""
        if not self.started_at:
            return {}
        fields = {"started_at": self.started_at, "ended_at": self.ended_at, "loaded_seconds": self.loaded_seconds,
                  "pauses": self.pauses, "rep_times": self.rep_times}
        return fields if self.gap_seconds is None else {**fields, "gap_seconds": self.gap_seconds}


class Watcher:
    """What a session and the demo share: the page, the errors log, and readings that survive a dropped link."""

    def __init__(self, machine, console: Console, display: Display, errors_path: pathlib.Path):
        self.machine, self.console, self.display = machine, console, display
        self.errors_path = errors_path
        self._last_frame = None

    def show(self, text: str | None = None, **changes) -> None:
        self.display.show(text, **changes)

    def note(self, text: str) -> None:
        """Write a problem to the errors log, with where things stood and the machine's last reply."""
        state = self.display.state
        where = [(state.get("exercise") or {}).get("name"), (state.get("set") or {}).get("text"),
                 f"phase {state.get('phase')}"]
        if self._last_frame is not None:
            where.append(f"last reply {self._last_frame.raw.hex()}")
        note_error(self.errors_path, f"{text} | {', '.join(part for part in where if part)}")

    async def _telemetry(self):
        """One reading from the machine. If the link has dropped it is opened again first.

        Nothing is sent while reconnecting but requests for a reading. The machine's rep totals
        keep running without us, so a set carries on with the right count.
        """
        try:
            self._last_frame = await self.machine.telemetry()
            return self._last_frame
        except LINK_ERRORS as exc:
            self.note(f"lost the machine ({exc!r}); reconnecting")
        self.show("    Lost the machine. Reconnecting…", link="lost")
        loop = asyncio.get_running_loop()
        give_up = loop.time() + RECONNECT_SECONDS
        while True:
            try:
                await self.machine.reconnect()
                self._last_frame = await self.machine.telemetry()
                break
            except LINK_ERRORS as exc:
                if loop.time() >= give_up:
                    self.note(f"could not reconnect in {RECONNECT_SECONDS} s ({exc!r})")
                    self.show(None, link=None)
                    raise
            self.console.pending()  # q still quits
            await asyncio.sleep(RECONNECT_EVERY)
        self.note("reconnected")
        self.show("    Reconnected.", link=None)
        return self._last_frame


class Session(Watcher):
    def __init__(self, machine, console: Console, display: Display, key: str, plan: dict, program: dict,
                 today: dt.date, log_path: pathlib.Path = LOG, force_kg: int | None = None):
        super().__init__(machine, console, display, log_path.with_name("errors.log"))
        self.plan, self.program = plan, program
        self.key = key
        self.today = today
        self.week = week_number(program["start_date"], today)
        self.log_path = log_path
        self.history = read_history(log_path)
        self.skip_path = log_path.with_name(log_path.stem + "-skipped.jsonl")
        self.samples_path = samples_path(log_path, today)
        self.force_kg = force_kg
        self._unsaved: dict | None = None
        self._logged: list[dict] = []  # this exercise's sets, for the page
        self._summary: list[dict] = []  # "next time" lines per finished exercise
        self._rest_end = 0.0  # set when a set ends, so the rest runs from then whatever comes next
        self._rest_total = program["rest_seconds"]
        self._last_set_end: float | None = None  # this run only, so a resumed session starts without a gap
        self._mode_set: tuple[int | None, str] = (None, "standard")

    def _rest_for(self, seconds: int) -> None:
        """Start the rest clock now, as a set ends. 0 means there is nothing to rest from."""
        self._rest_end = asyncio.get_running_loop().time() + seconds
        self._rest_total = seconds or self._rest_total

    def _rest_after(self, last: bool, index: int) -> int:
        """The rest a set earns: the usual one, or the one before the next exercise. None at the very end."""
        if not last:
            return self.program["rest_seconds"]
        if index + 1 >= len(self.plan["exercises"]):
            return 0
        return self.program.get("rest_between_exercises_seconds", self.program["rest_seconds"])

    def _save(self) -> None:
        if self._unsaved:
            self.log_path.parent.mkdir(exist_ok=True)
            with self.log_path.open("a") as out:
                out.write(json.dumps(self._unsaved) + "\n")
            self._unsaved = None

    def _save_samples(self, movement: str, number: int, result: SetResult) -> None:
        """Every reply the machine gave during the set, for rep-level analysis later."""
        if not result.samples:
            return
        self.samples_path.parent.mkdir(parents=True, exist_ok=True)
        with self.samples_path.open("a") as out:
            out.write(json.dumps({"date": self.today.isoformat(), "exercise": movement, "set": number,
                                  "kg": result.kg, "mode": result.mode, "started_at": result.started_at,
                                  "samples": result.samples}) + "\n")

    def _gap(self, now: float) -> int | None:
        return None if self._last_set_end is None else round(now - self._last_set_end)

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

        Keyboard: a number changes the weight (or corrects the last reps while resting), e ends
        the set here, s skips the exercise, Enter skips the rest. The page sends "kg 28",
        "reps 9", "rest", "e", "s".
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
        if line == "e":
            return ("end", None)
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
        total = self._rest_total
        remaining = math.ceil(self._rest_end - loop.time())
        resting = remaining > 0
        if resting:
            self.show(f"    Rest {remaining} s (Enter = skip, number = correct the reps just logged; "
                      "the handle button starts the next set)" if announce_rest else None,
                      phase="rest", rest={"remaining": remaining, "total": total})
        else:
            self.show("\n".join(lines), phase="ready", rest=None)
        while True:
            if any((await self._telemetry()).loaded):
                return None
            command = self._command(resting)
            if command and command[0] == "reps":
                if self._unsaved:
                    self._unsaved["reps"] = command[1]
                    verdict = (early_text(command[1]) if self._unsaved.get("ended_early")
                               else verdict_for(command[1], *self._unsaved["target"]))
                    self._logged[-1].update(reps=command[1], verdict=verdict)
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
        while any((await self._telemetry()).loaded):
            self._command()
            await asyncio.sleep(POLL_SECONDS)

    async def _wait_for_regrip(self, count: int, low: int):
        """The machine was unloaded short of the rep range, which may be a slip rather than the end.

        Returns the telemetry frame once it is loaded again, or None if the set is ended here.
        """
        self.show(f"    Paused at {count} rep{'' if count == 1 else 's'}, under {low}. Re-grip, then press the "
                  "handle button to carry on (e = end the set here, q = quit)", phase="paused")
        while True:
            frame = await self._telemetry()
            if any(frame.loaded):
                return frame
            command = self._command()  # the weight stays as it is until the set is over
            if command and command[0] == "end":
                return None
            await asyncio.sleep(POLL_SECONDS)

    async def _run_set(self, label: dict, kg: int, slow: bool, per_side: bool,
                       target: tuple[int, int]) -> SetResult | None:
        """Run one set. Returns how it went, or None to skip the exercise.

        kg is the working weight that gets logged; an eccentric set may send a scaled number.
        The weight is set first, while unloaded, so pressing the handle button during the rest
        starts the set. Unloading short of the rep range pauses the set instead of ending it.
        If the machine goes mid-set and does not come back, the result carries the failure.
        """
        low, high = target
        announce_rest = True
        unanswered = 0
        while True:
            if any((await self._telemetry()).loaded):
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
            except LINK_ERRORS:
                unanswered += 1
                if unanswered >= 3:
                    raise
                await self._telemetry()  # opens the link again if it has dropped
                continue
            lines = []
            if slow:
                lines.append(f"  Last set, eccentric mode: {sent / 2:g} kg up, {sent} kg down. Lower over about 3 seconds."
                             if eccentric else "  Last set: lower over about 3 seconds.")
            lines.append(f"  {label['text']}  {sent} kg · aim for {reps_text(low, high)} reps"
                         + (" each side" if per_side else "") + f", {effort_text(self.week)} (not to failure)")
            lines.append("    Press the handle button to load when ready "
                         "(number = change weight, e = end this set here, s = skip exercise, q = quit)")
            self.show(None, reps=NO_REPS, timer=None, set={
                **label, "timed": False, "kg": sent, "working_kg": kg, "mode": mode, "slow": slow,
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
            elif command[0] == "end":
                return SetResult(kg, mode, ended_early=True)  # not doing this set
        frame = await self._telemetry()
        loop = asyncio.get_running_loop()
        loaded_at = stretch = loop.time()
        result = SetResult(kg, mode, started_at=time_now(), gap_seconds=self._gap(loaded_at),
                           rep_times={"left": [], "right": []}, samples=[[0.0, frame.raw.hex()]])
        start, carried, left, right, shown = frame.reps, (0, 0), 0, 0, None
        # The photo follows the cable: start pose first, then whichever end the cable is nearer.
        poses = label.get("poses")
        tracker = PoseTracker(poses["start"], expected_travel(self.history, label["movement"])) if poses else None
        pose = tracker.update(max(frame.position)) if tracker else None
        self.show("    Loaded. Press the handle button again when the set is done.",
                  phase="loaded", rest=None, reps={**NO_REPS, "pose": pose})
        try:
            while True:
                while any(frame.loaded):
                    self._command()  # q quits; anything else is ignored while under load
                    await asyncio.sleep(POLL_SECONDS)
                    frame = await self._telemetry()
                    elapsed = round(loop.time() - loaded_at, 2)
                    result.samples.append([elapsed, frame.raw.hex()])
                    # Never backwards, so the count holds even if the machine's total were to restart.
                    counted = (max(left, carried[0] + frame.reps[0] - start[0]),
                               max(right, carried[1] + frame.reps[1] - start[1]))
                    result.rep_times["left"] += [elapsed] * (counted[0] - left)
                    result.rep_times["right"] += [elapsed] * (counted[1] - right)
                    left, right = counted
                    now = tracker.update(max(frame.position), rep_counted=left + right > 0) if tracker else None
                    if (left, right) == shown and now == pose:
                        continue
                    count = counted_reps(left, right, per_side)
                    text = None
                    if (left, right) != shown:
                        shown = (left, right)
                        tally = f"L {left}  R {right}" if per_side else str(counted_reps(left, right, False))
                        goal = "  ← top of the range, that's the set" if count >= high else ""
                        text = f"    reps: {tally} of {reps_text(low, high)}{goal}"
                    pose = now
                    self.show(text, reps={"count": count, "left": left, "right": right, "top": count >= high, "pose": pose})
                result.loaded_seconds += loop.time() - stretch
                count = counted_reps(left, right, per_side)
                if count >= low:
                    break
                result.pauses += 1
                frame = await self._wait_for_regrip(count, low)
                if frame is None:
                    result.ended_early = True
                    break
                # Count on from where it was, whatever the machine's own total did across the unload.
                carried, start, stretch = (left, right), frame.reps, loop.time()
                result.samples.append([round(stretch - loaded_at, 2), frame.raw.hex()])
                self.show("    Loaded again. Carry on.", phase="loaded")
        except LINK_ERRORS as exc:
            result.failure = exc
            if any(frame.loaded):  # it went under load, not during a pause
                result.loaded_seconds += loop.time() - stretch
        self._last_set_end = loop.time()
        result.left, result.right, result.travel = left, right, tracker.travel if tracker else 0
        result.ended_at, result.loaded_seconds = time_now(), round(result.loaded_seconds, 1)
        return result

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

    def _remember_skip(self, exercise: dict) -> None:
        self.skip_path.parent.mkdir(exist_ok=True)
        with self.skip_path.open("a") as out:
            out.write(json.dumps({"date": self.today.isoformat(), "exercise": exercise["name"]}) + "\n")

    def _already_done(self, exercise: dict, done: int, sets: int) -> bool:
        if done >= sets or exercise["name"] in skipped_today(self.skip_path, self.today):
            self.show("  Already logged today." if done >= sets else "  Skipped earlier today.")
            return True
        if done:
            self.show(f"  Resuming after {done} logged set(s).")
        return False

    async def _weighted(self, index: int, exercise: dict) -> None:
        """An exercise on the machine: sets of counted reps at a weight."""
        names = movements(exercise)
        sets, (low, high) = sets_for(exercise, self.week), exercise["reps"]
        per_side = exercise.get("per_side", False)
        self._logged = [
            {"set": row["set"], "part": row["exercise"].split(": ")[1] if len(names) > 1 else None,
             "reps": row["reps"], "kg": row["kg"], "ended_early": row.get("ended_early", False),
             "verdict": early_text(row["reps"]) if row.get("ended_early") else ""}
            for row in self.history
            if row["date"] == self.today.isoformat() and row["exercise"] in names]
        self.show(f"\n{exercise['name']}: {sets} × {reps_text(low, high)}" + (" each side" if per_side else "")
                  + (f"  ({exercise['note']})" if exercise.get("note") else ""),
                  logged=list(self._logged),
                  exercise={"name": exercise["name"], "note": exercise.get("note"), "sets": sets,
                            "reps_text": reps_text(low, high), "per_side": per_side, "timed": False,
                            "index": index + 1, "count": len(self.plan["exercises"]),
                            "pictures": pictures_for(names[0])})
        done = min(sets_done_today(self.history, name, self.today) for name in names)
        if self._already_done(exercise, done, sets):
            return
        weights = {name: await self._starting_weight(name, exercise) for name in names}
        skipped = False
        for number in range(done + 1, sets + 1):
            last = number == sets
            worked = False
            slow = last and exercise.get("eccentric_last_set", False)
            for name in names:
                part = name.split(": ")[1] if len(names) > 1 else None
                label = {"text": f"Set {number}/{sets}" + (f" {part}" if part else ""),
                         "number": number, "of": sets, "part": part, "last": last, "movement": name,
                         "pictures": pictures_for(name), "poses": poses_for(name)}
                result = await self._run_set(label, weights[name], slow, per_side, (low, high))
                self._rest_for(0)  # the parts of a superset run back to back
                if result is None:
                    skipped = True
                    break
                self._save()
                weights[name] = result.kg
                reps = counted_reps(result.left, result.right, per_side)
                worked = worked or reps > 0
                if result.failure and reps < low:
                    # Short of the range it is no finished set: it is offered again next run.
                    self._save_samples(name, number, result)
                    raise result.failure
                self._unsaved = {
                    "date": self.today.isoformat(), "key": self.key,
                    "session": self.plan["name"], "exercise": name,
                    "set": number, "sets_planned": sets, "kg": weights[name],
                    "mode": result.mode,
                    "reps": reps, "reps_left": result.left, "reps_right": result.right, "target": [low, high],
                    "travel": result.travel, **result.timing(),
                }
                self._save_samples(name, number, result)
                if result.ended_early:
                    self._unsaved["ended_early"] = True
                if result.failure:
                    self._unsaved["interrupted"] = True  # the count is what the machine had shown by then
                    self._save()
                    raise result.failure
                verdict = early_text(reps) if result.ended_early else verdict_for(reps, low, high)
                self._logged.append({"set": number, "part": part, "reps": reps, "kg": weights[name],
                                     "ended_early": result.ended_early, "verdict": verdict})
                hint = "" if reps >= low else "; type a lighter weight at the next prompt if it was a grind"
                self.show("    Set skipped." if result.ended_early and not reps
                          else f"    Logged {reps} rep{'' if reps == 1 else 's'} at {weights[name]} kg ({verdict}{hint}).",
                          logged=list(self._logged))
            if skipped:
                break
            self._rest_for(self._rest_after(last, index) if worked else 0)  # nothing to rest from
        self._save()
        if skipped:
            self._remember_skip(exercise)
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

    async def _timed(self, index: int, exercise: dict) -> None:
        """An exercise off the machine: rounds against the clock, with the reps typed in after."""
        name, rounds = exercise["name"], exercise["sets"]
        seconds = 10 if self.force_kg else exercise["timed_seconds"]  # a test run keeps rounds short
        earlier = last_session_reps(self.history, name, self.today)
        self._logged = [{"set": row["set"], "part": None, "reps": row["reps"], "kg": None, "verdict": ""}
                        for row in self.history
                        if row["date"] == self.today.isoformat() and row["exercise"] == name]
        self.show(f"\n{name}: {rounds} rounds of {clock_text(seconds)}"
                  + (f"  ({exercise['note']})" if exercise.get("note") else "")
                  + (f"\n  Last time: {', '.join(map(str, earlier))}" if earlier else ""),
                  logged=list(self._logged),
                  exercise={"name": name, "note": exercise.get("note"), "sets": rounds,
                            "reps_text": clock_text(seconds), "per_side": False, "timed": True,
                            "index": index + 1, "count": len(self.plan["exercises"]),
                            "pictures": pictures_for(name), "previous": earlier})
        if self._already_done(exercise, sets_done_today(self.history, name, self.today), rounds):
            return
        for number in range(len(self._logged) + 1, rounds + 1):
            beat = earlier[number - 1] if number <= len(earlier) else None
            done = await self._run_round(name, number, rounds, seconds, beat)
            self._rest_for(0)
            self._save()
            if done is None:
                self._remember_skip(exercise)
                return
            reps, times = done
            self._unsaved = {
                "date": self.today.isoformat(), "key": self.key, "session": self.plan["name"],
                "exercise": name, "set": number, "sets_planned": rounds, "kg": 0, "mode": "timed",
                "seconds": seconds, "reps": reps, "reps_left": 0, "reps_right": 0, "target": None, **times,
            }
            verdict = "" if beat is None else f"last time {beat}"
            self._logged.append({"set": number, "part": None, "reps": reps, "kg": None, "verdict": verdict})
            self.show(f"    Logged {reps} reps" + (f" ({verdict})." if verdict else "."), logged=list(self._logged))
            self._rest_for(self._rest_after(number == rounds, index))
        self._save()

    async def _run_round(self, name: str, number: int, rounds: int, seconds: int,
                         beat: int | None) -> tuple[int, dict] | None:
        """One timed round. Returns the reps typed in afterwards and when it ran, or None to skip the exercise."""
        loop = asyncio.get_running_loop()
        total = self._rest_total
        label = f"Round {number}/{rounds}"
        self.show(None, reps=NO_REPS, timer=None, set={
            "text": label, "number": number, "of": rounds, "part": None, "last": number == rounds,
            "movement": name, "pictures": pictures_for(name), "poses": None, "timed": True,
            "seconds": seconds, "beat": beat, "kg": None, "working_kg": None, "mode": "timed",
            "slow": False, "eccentric": None, "callout": None, "target": None, "per_side": False,
            "effort": "as many good reps as you can",
        })
        ready = (f"  {label}  {clock_text(seconds)}" + (f" · last time {beat}" if beat is not None else "")
                 + "\n    Press Enter to start (s = skip exercise, q = quit)")
        remaining = math.ceil(self._rest_end - loop.time())
        resting = remaining > 0
        if resting:
            self.show(f"    Rest {remaining} s (Enter = start the next round, number = correct the reps just logged)",
                      phase="rest", rest={"remaining": remaining, "total": total})
        else:
            self.show(ready, phase="timed_ready", rest=None)
        while True:
            line = self.console.pending()
            if line is not None:
                line = line.strip().lower()
                typed = line.removeprefix("reps ").strip()
                if line in ("", "start"):
                    break
                if line == "s":
                    return None
                if line == "rest":
                    self._rest_end = loop.time()
                elif typed.isdigit() and self._unsaved:
                    self._unsaved["reps"] = int(typed)
                    self._logged[-1]["reps"] = int(typed)
                    self.show(f"    Logged as {typed} reps.", logged=list(self._logged))
            if resting:
                left = math.ceil(self._rest_end - loop.time())
                if left <= 0:
                    resting = False
                    self.show(ready, phase="timed_ready", rest=None)
                elif left != remaining:
                    remaining = left
                    self.show(None, rest={"remaining": remaining, "total": total})
            await asyncio.sleep(POLL_SECONDS)
        end, shown = loop.time() + seconds, seconds
        times = {"started_at": time_now()}
        if self._gap(loop.time()) is not None:
            times["gap_seconds"] = self._gap(loop.time())
        self.show("    Go.", phase="timed", rest=None, timer={"remaining": seconds, "total": seconds})
        while (left := math.ceil(end - loop.time())) > 0:
            self.console.pending()  # q quits; nothing else matters mid-round
            if left != shown:
                shown = left
                self.show(None, timer={"remaining": left, "total": seconds})
            await asyncio.sleep(min(POLL_SECONDS, 0.1))
        self.show("    Time.", timer={"remaining": 0, "total": seconds})
        self._last_set_end, times["ended_at"] = loop.time(), time_now()
        while True:
            answer = await self._ask("    How many reps? ", "reps")
            if answer.strip().isdigit():
                return int(answer), times

    async def run(self) -> None:
        exercises = self.plan["exercises"]
        finished: set[int] = set()
        # The phrase for the end is sent now, so the page can fetch its sound while there is still
        # something to fetch it from: the page stops being served seconds after the session ends.
        praise = praise_for(self.history, self.today)
        self.show(f"{self.plan['name']} — week {self.week}, {self.today}",
                  title=session_title(self.today, self.plan), week=self.week, phase="starting", praise=praise)
        try:
            for index, exercise in enumerate(exercises):
                self.show(None, exercises=self._exercise_list(index, finished))
                await (self._timed if exercise.get("timed_seconds") else self._weighted)(index, exercise)
                finished.add(index)
            from . import analysis  # here, not at the top: it is built on this module

            self._save()
            # One thing to take from today, worked out from the log by fixed rules.
            insight = analysis.top_insight(analysis.session_facts(
                read_history(self.log_path), skipped_today(self.skip_path, self.today), self.plan, self.program,
                self.today))
            self.show(f"\nSession complete. {praise_text(praise)}"
                      + (f"\n  {insight['headline']}. {insight['detail']}" if insight else ""),
                      phase="done", rest=None, timer=None, exercises=self._exercise_list(-1, finished),
                      praise=praise, insight=insight)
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
    awake = keep_awake() if program.get("keep_screen_on", True) else None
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
        for stale in (log_path, log_path.with_name("test-skipped.jsonl"), samples_path(log_path, today)):
            stale.unlink(missing_ok=True)
        program = {**program, "rest_seconds": 10, "rest_between_exercises_seconds": 10}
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
            session = Session(machine, console, display, key, plan, program, today, log_path, test_kg)
            machine.on_event = session.note  # every request the machine leaves unanswered goes in the errors log
            await session.run()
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
    except LINK_ERRORS as exc:
        note_error(log_path.with_name("errors.log"), f"gave up on the machine: {exc!r}")
        display.show(f"Lost the connection to the machine ({exc or type(exc).__name__}). Sets finished so far are saved.",
                     phase="error", message="Lost the connection to the machine. Sets finished so far are "
                                            "saved. Run workout again to pick up where you left off.")
    except Exception:
        # Anything unforeseen: say so on the page rather than leave it hanging, and keep the details.
        note_error(log_path.with_name("errors.log"), "unexpected error\n" + traceback.format_exc())
        traceback.print_exc()
        display.show(None, phase="error", message="The workout program hit an error and stopped. Sets finished "
                                                  "so far are saved. Run workout again to pick up where you "
                                                  "left off. The details are in logs/errors.log.")
    finally:
        if web:
            await web.stop()
        if awake:
            awake.terminate()
        if log_path == LOG and read_history(log_path):
            await send_to_coach(log_path)


async def send_to_coach(log_path: pathlib.Path) -> None:
    """Copy the log to the Coach log sheet. A failure only goes in the errors log: the next run resends."""
    from . import coach_feed

    try:
        written = await asyncio.to_thread(coach_feed.sync, log_path)
        print(f"Sent {written} sets to the Coach log sheet.")
    except Exception as exc:  # no network, no url yet, the sheet refused: never spoil the end of a workout
        note_error(log_path.with_name("errors.log"), f"could not send to the Coach log sheet: {exc!r}")
        print(f"Could not send to the Coach log sheet ({exc}). It is retried after the next workout.")
