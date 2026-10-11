"""What to take from a finished session: facts worked out from the log, then notes by fixed rules.

`session_facts` turns the log into plain numbers. `insights` turns those into notes, most important
first, and the first one is what the page shows. No AI, and nothing leaves this Mac. The facts are
also what a later, AI-worded version would be given.
"""

import datetime as dt
import pathlib
import re

from .device import MIN_KG
from .workout import (DAYS, LOG, clock_text, load_yaml, movements, next_kg, read_history, sets_for, skipped_today,
                      week_number)

# Thresholds, all first guesses to be tuned against real sessions (`cli.py review`).
HEAVY_SETS = 2        # this many sets cut short or under the range: the weight is too heavy
NEARLY_REPS = 3       # this close, in total, to every set reaching the top
UNEVEN_REPS = 2       # left and right differ by this much
FADE_REPS, FADE_SHARE = 4, 0.3      # first set to last: this many reps and this share of the first
REST_LONG, REST_SHORT = 1.5, 0.6    # rest taken against rest planned
REST_SETS = 3         # rests needed before the average says anything


def short_name(name: str) -> str:
    """'Flat bench press (long bar)' -> 'Flat bench press'; a superset part -> the part."""
    return re.sub(r"\s*\(.*\)$", "", name.split(": ")[-1])


def load_of(row: dict) -> int:
    """Kilograms lifted in a set. The weight is per cable, so a set that moved both cables counts twice."""
    cables = 2 if row.get("reps_left") and row.get("reps_right") else 1
    return row["kg"] * row["reps"] * cables


def _session_totals(rows: list[dict]) -> dict:
    return {"sets": sum(1 for row in rows if row["reps"]), "reps": sum(row["reps"] for row in rows),
            "load": sum(load_of(row) for row in rows)}


def _latest(rows: list[dict]) -> list[dict]:
    """The rows from the most recent day among these."""
    day = max(row["date"] for row in rows)
    return [row for row in rows if row["date"] == day]


def _movement(name: str, rows: list[dict], earlier: list[dict], per_side: bool, through: list[dict],
              step_kg: int) -> dict:
    last = rows[-1]
    timed = last["mode"] == "timed"
    facts = {
        "name": name, "short_name": short_name(name), "timed": timed, "per_side": per_side,
        "kg": None if timed else last["kg"], "target": last["target"],
        "sets_done": len(rows), "sets_planned": last["sets_planned"],
        "sets_worked": sum(1 for row in rows if row["reps"]),  # a skipped set is logged but was not done
        "reps": [row["reps"] for row in rows],
        "left": sum(row.get("reps_left", 0) for row in rows), "right": sum(row.get("reps_right", 0) for row in rows),
        "ended_early": sum(1 for row in rows if row.get("ended_early")),
        "load": sum(load_of(row) for row in rows),
        "previous": None,
    }
    if earlier:
        before = _latest(earlier)
        facts["previous"] = {"date": before[0]["date"], "kg": None if timed else before[-1]["kg"],
                             "reps": [row["reps"] for row in before], "load": sum(load_of(row) for row in before)}
    if timed:
        return facts
    low, high = last["target"]
    early = facts["ended_early"]
    finished = len(rows) >= last["sets_planned"] and not early
    solid = [row["kg"] for row in earlier if not row.get("ended_early") and row["reps"] >= row["target"][0]]
    rests = [row["gap_seconds"] for row in rows if row["set"] > 1 and row.get("gap_seconds")] if ": " not in name else []
    facts.update({
        # A set that was started and came in under the range (a skipped set says nothing about the weight).
        "short": sum(1 for row in rows if row["reps"] and (row.get("ended_early") or row["reps"] < low)),
        "at_top": sum(1 for row in rows if row["reps"] >= high and not row.get("ended_early")),
        "in_range": finished and all(row["reps"] >= low for row in rows),
        "next_kg": next_kg(through, name, step_kg),
        "reps_to_step": sum(max(0, high - row["reps"]) for row in rows) if finished else None,
        "best_kg_before": max(solid) if solid else None,
        "standard_reps": [row["reps"] for row in rows if row["mode"] == "standard" and not row.get("ended_early")],
        "rest_average": round(sum(rests) / len(rests)) if rests else None,
    })
    return facts


def _week(history: list[dict], schedule: dict, today: dt.date) -> dict:
    monday = today - dt.timedelta(days=today.weekday())
    lifts = [schedule[day]["lift"] for day in DAYS if schedule.get(day, {}).get("lift")]

    def logged(through: dt.date) -> set:
        return {row.get("key") for row in history if monday.isoformat() <= row["date"] <= through.isoformat()}

    now, before = logged(today), logged(today - dt.timedelta(days=1))
    complete = bool(lifts) and all(lift in now for lift in lifts)
    return {"lifts_scheduled": len(lifts), "lifts_done": sum(1 for lift in lifts if lift in now),
            "complete": complete, "completed_today": complete and not all(lift in before for lift in lifts)}


def _streak(history: list[dict], schedule: dict, today: dt.date, start: dt.date) -> int:
    """Scheduled lifts done in a row, counting back from today. A lift counts if it was logged that week."""
    weeks: dict[dt.date, set] = {}
    for row in history:
        day = dt.date.fromisoformat(row["date"])
        weeks.setdefault(day - dt.timedelta(days=day.weekday()), set()).add(row.get("key"))
    count = 0
    monday = today - dt.timedelta(days=today.weekday())
    while monday + dt.timedelta(days=6) >= start:
        for offset in reversed(range(7)):
            lift = schedule.get(DAYS[offset], {}).get("lift")
            day = monday + dt.timedelta(days=offset)
            if not lift or day > today or day < start:
                continue
            if lift not in weeks.get(monday, ()):
                return count
            count += 1
        monday -= dt.timedelta(days=7)
    return count


def _minutes(rows: list[dict]) -> int | None:
    stamps = sorted(stamp for row in rows for stamp in (row.get("started_at"), row.get("ended_at")) if stamp)
    if len(stamps) < 2:
        return None
    return round((dt.datetime.fromisoformat(stamps[-1]) - dt.datetime.fromisoformat(stamps[0])).total_seconds() / 60)


def session_facts(history: list[dict], skipped: set[str], plan: dict, program: dict, today: dt.date) -> dict:
    """Everything the rules look at, as plain numbers that can be printed or sent as JSON."""
    day = today.isoformat()
    rows = [row for row in history if row["date"] == day]
    earlier = [row for row in history if row["date"] < day]
    through = earlier + rows
    week = week_number(program["start_date"], today)
    per_side = {name: exercise.get("per_side", False) for exercise in plan["exercises"] for name in movements(exercise)}
    key = rows[-1].get("key") if rows else None
    same_lift = [row for row in earlier if key and row.get("key") == key]
    rests = [row["gap_seconds"] for row in rows
             if row["set"] > 1 and row.get("gap_seconds") and ": " not in row["exercise"] and row["mode"] != "timed"]
    return {
        "date": day, "key": key, "lift": plan["name"], "lift_short": plan["name"].split(":")[0], "week": week,
        **_session_totals(rows),
        "sets_planned": sum(sets_for(exercise, week) * len(movements(exercise)) for exercise in plan["exercises"]),
        "exercises_skipped": sorted(skipped),
        "minutes": _minutes(rows),
        "rest": {"planned": program["rest_seconds"], "sets": len(rests),
                 "average": round(sum(rests) / len(rests)) if rests else None},
        "previous": ({"date": _latest(same_lift)[0]["date"], **_session_totals(_latest(same_lift))}
                     if same_lift else None),
        "week_progress": _week(through, program.get("schedule", {}), today),
        "streak": _streak(through, program.get("schedule", {}), today, program["start_date"]),
        "step_kg": program["step_kg"],
        "movements": [
            _movement(name, [row for row in rows if row["exercise"] == name],
                      [row for row in earlier if row["exercise"] == name], per_side.get(name, False), through,
                      program["step_kg"])
            for name in dict.fromkeys(row["exercise"] for row in rows)],
    }


def _note(kind: str, headline: str, detail: str, movement: str | None = None) -> dict:
    return {"kind": kind, "movement": movement, "headline": headline, "detail": detail}


def _machine(facts: dict) -> list[dict]:
    return [move for move in facts["movements"] if not move["timed"]]


def _listed(numbers: list[int]) -> str:
    return ", ".join(map(str, numbers))


def too_heavy(facts: dict) -> list[dict]:
    heavy = [move for move in _machine(facts) if move["short"] >= HEAVY_SETS]
    if not heavy:
        return []
    move = max(heavy, key=lambda move: move["short"])
    lighter = move["kg"] - facts["step_kg"]
    return [_note("too_heavy", f"{move['short_name']}: {move['kg']} kg is heavy for now",
                  f"{move['short']} of {move['sets_worked']} sets came in under {move['target'][0]}."
                  + (f" Try {lighter} kg next time." if lighter >= MIN_KG else ""), move["name"])]


def new_best(facts: dict) -> list[dict]:
    bests = [move for move in _machine(facts)
             if move["in_range"] and move["best_kg_before"] and move["kg"] > move["best_kg_before"]]
    if not bests:
        return []
    move = max(bests, key=lambda move: move["kg"] / move["best_kg_before"])
    return [_note("new_best", f"{move['short_name']}: new best at {move['kg']} kg",
                  f"Up from {move['best_kg_before']} kg, every set in range.", move["name"])]


def week_complete(facts: dict) -> list[dict]:
    week = facts["week_progress"]
    if not week["completed_today"]:
        return []
    lifts = week["lifts_scheduled"]
    return [_note("week_complete", f"Week {facts['week']} done: all {lifts} lifts",
                  f"{facts['streak']} sessions in a row without a miss." if facts["streak"] > lifts
                  else "Every lift on the schedule, done.")]


def moving_up(facts: dict) -> list[dict]:
    ups = [move for move in _machine(facts) if move["next_kg"] and move["next_kg"] > move["kg"]]
    if not ups:
        return []
    if len(ups) == 1:
        move = ups[0]
        return [_note("moving_up", f"{move['short_name']}: up to {move['next_kg']} kg next time",
                      f"Every set hit {move['target'][1]} at {move['kg']} kg.", move["name"])]
    named = [f"{move['short_name']} {move['next_kg']} kg" for move in ups[:4]]
    more = [f"and {len(ups) - 4} more"] if len(ups) > 4 else []
    return [_note("moving_up", f"{len(ups)} lifts move up next time", " · ".join(named + more))]


def more_reps(facts: dict) -> list[dict]:
    def gain(move: dict) -> int:
        """Reps gained over the sets done both times, so an extra set this week is not counted as progress."""
        before = move["previous"]
        if not before or before["kg"] != move["kg"] or move["sets_done"] < len(before["reps"]):
            return 0
        return sum(move["reps"][:len(before["reps"])]) - sum(before["reps"])

    gains = [(gain(move), move) for move in facts["movements"] if gain(move) > 0]
    if not gains:
        return []
    more, move = max(gains, key=lambda pair: pair[0])
    sets, before = len(move["previous"]["reps"]), sum(move["previous"]["reps"])
    total = sum(move["reps"][:sets])
    words = "rounds" if move["timed"] else "sets"
    over = f" over the first {sets} {words}" if move["sets_done"] > sets else f" across {sets} rounds" if move["timed"] else ""
    return [_note("more_reps", f"{move['short_name']}: {more} more rep{'' if more == 1 else 's'} than last time",
                  f"{total}{over}{'' if move['timed'] else f' at {move["kg"]} kg'}, up from {before}.", move["name"])]


def nearly_there(facts: dict) -> list[dict]:
    close = [move for move in _machine(facts) if move["reps_to_step"] and move["reps_to_step"] <= NEARLY_REPS]
    if not close:
        return []
    move = min(close, key=lambda move: move["reps_to_step"])
    short, high = move["reps_to_step"], move["target"][1]
    return [_note("nearly_there", f"{move['short_name']}: {short} rep{'' if short == 1 else 's'} from moving up",
                  f"{_listed(move['reps'])} at {move['kg']} kg. Every set at {high} takes it to "
                  f"{move['kg'] + facts['step_kg']} kg.", move["name"])]


def uneven_sides(facts: dict) -> list[dict]:
    uneven = [move for move in _machine(facts)
              if move["per_side"] and move["left"] and move["right"] and abs(move["left"] - move["right"]) >= UNEVEN_REPS]
    if not uneven:
        return []
    move = max(uneven, key=lambda move: abs(move["left"] - move["right"]))
    behind = "left" if move["left"] < move["right"] else "right"
    return [_note("uneven_sides", f"{move['short_name']}: {behind} side is behind",
                  f"Left {move['left']}, right {move['right']}. Start with the {behind} next time.", move["name"])]


def fading(facts: dict) -> list[dict]:
    def drop(move: dict) -> int:
        reps = move["standard_reps"]
        return reps[0] - reps[-1] if len(reps) >= 2 else 0

    faded = [move for move in _machine(facts)
             if drop(move) >= FADE_REPS and drop(move) >= FADE_SHARE * move["standard_reps"][0]]
    if not faded:
        return []
    move = max(faded, key=drop)
    planned, rested = facts["rest"]["planned"], move["rest_average"]
    return [_note("fading", f"{move['short_name']} faded: {_listed(move['standard_reps'])}",
                  f"Rests averaged {clock_text(rested)} against {clock_text(planned)} planned."
                  if rested and rested < 0.8 * planned else "A longer rest between sets may hold the reps up.",
                  move["name"])]


def rest_taken(facts: dict) -> list[dict]:
    rest = facts["rest"]
    if rest["sets"] < REST_SETS:
        return []
    ratio = rest["average"] / rest["planned"]
    if REST_SHORT <= ratio <= REST_LONG:
        return []
    return [_note("rest", f"Rests ran {'long' if ratio > 1 else 'short'}: {clock_text(rest['average'])} on average",
                  f"The plan is {clock_text(rest['planned'])}.")]


def baseline(facts: dict) -> list[dict]:
    if facts["previous"] or not facts["sets"]:
        return []
    return [_note("baseline", f"Baselines set for {facts['lift_short']}",
                  f"{facts['sets']} sets logged. Next time there are numbers to beat.")]


def totals(facts: dict) -> list[dict]:
    if not facts["sets"]:
        return []
    detail = f"{facts['load']:,} kg lifted." if facts["load"] else "All of it off the machine."
    before = facts["previous"]
    if before and before["load"] and facts["load"]:
        change = round((facts["load"] / before["load"] - 1) * 100)
        detail += (f" Level with the last {facts['lift_short']}." if change == 0
                   else f" {'Up' if change > 0 else 'Down'} {abs(change)}% on the last {facts['lift_short']}.")
    sets, reps = facts["sets"], facts["reps"]
    return [_note("totals", f"{sets} set{'' if sets == 1 else 's'}, {reps} rep{'' if reps == 1 else 's'}", detail)]


# Most important first. The first rule with something to say gives the note on the page.
RULES = [too_heavy, new_best, week_complete, moving_up, more_reps, nearly_there, uneven_sides, fading, rest_taken,
         baseline, totals]


def insights(facts: dict) -> list[dict]:
    return [note for rule in RULES for note in rule(facts)]


def top_insight(facts: dict) -> dict | None:
    notes = insights(facts)
    return notes[0] if notes else None


def review(log_path: pathlib.Path = LOG, day: dt.date | None = None) -> tuple[dict, list[dict]] | None:
    """Facts and notes for a logged day (the latest by default), or None if nothing is logged then."""
    history = read_history(log_path)
    dates = sorted({row["date"] for row in history})
    if not dates or (day and day.isoformat() not in dates):
        return None
    day = day or dt.date.fromisoformat(dates[-1])
    key = [row.get("key") for row in history if row["date"] == day.isoformat()][-1]
    skip_path = log_path.with_name(log_path.stem + "-skipped.jsonl")
    facts = session_facts(history, skipped_today(skip_path, day), load_yaml(f"lift_{key}"), load_yaml("program"), day)
    return facts, insights(facts)
