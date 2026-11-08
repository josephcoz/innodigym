"""Send the workout log to Joe's "Coach log" Google Sheet, where his coach (Claude Duet) reads it.

One row per set, with the numbers worked out (cables, total kg, result against the range, tempo) so
the reader does not have to know how this app logs. The whole log is sent every time: the sheet's
web app replaces rows by id, so resending is harmless and corrections reach the sheet.

The sheet's web-app URL and secret key live in ~/.config/coach-log/config.json, outside the repo.
"""

import datetime as dt
import json
import pathlib
import urllib.error
import urllib.request

from .analysis import load_of
from .workout import LOG, load_yaml, read_history, week_number

CONFIG = pathlib.Path.home() / ".config" / "coach-log" / "config.json"
TIMEOUT_SECONDS = 60


def _clock(stamp: str | None) -> str:
    return stamp[11:16] if stamp else ""


def sheet_row(row: dict, start: dt.date) -> dict:
    day = dt.date.fromisoformat(row["date"])
    timed = row["mode"] == "timed"
    reps, target = row["reps"], row.get("target")
    loaded = row.get("loaded_seconds")
    result = ""
    if target and not timed:
        result = "top" if reps >= target[1] else "in" if reps >= target[0] else "under"
    return {
        "id": f"{row['date']}|{row['exercise']}|{row['set']}",
        "date": row["date"], "weekday": f"{day:%a}", "program_week": week_number(start, day),
        "lift": row.get("session", ""), "exercise": row["exercise"], "set": row["set"],
        "sets_planned": row["sets_planned"], "mode": row["mode"],
        "kg_per_cable": "" if timed else row["kg"],
        "cables": "" if timed else (2 if row.get("reps_left") and row.get("reps_right") else 1),
        "reps": reps, "reps_left": row.get("reps_left", ""), "reps_right": row.get("reps_right", ""),
        "target_low": target[0] if target else "", "target_high": target[1] if target else "",
        "result": result, "ended_early": bool(row.get("ended_early")),
        "total_kg_moved": "" if timed else load_of(row),
        "rest_before_seconds": row.get("gap_seconds", ""),
        "started": _clock(row.get("started_at")), "ended": _clock(row.get("ended_at")),
        "seconds_under_load": loaded if loaded is not None else "",
        "seconds_per_rep": round(loaded / reps, 1) if loaded and reps else "",
        "timed_seconds": row.get("seconds", "") if timed else "",
    }


def rows(log_path: pathlib.Path = LOG) -> list[dict]:
    start = load_yaml("program")["start_date"]
    return [sheet_row(row, start) for row in read_history(log_path)]


def post(feed: str, payload_rows: list[dict], config_path: pathlib.Path = CONFIG) -> dict:
    """POST rows to the sheet and return its reply. Raises on anything but {"ok": true}."""
    config = json.loads(config_path.read_text())
    if not config.get("url"):
        raise RuntimeError(f"no web-app url in {config_path} yet")
    body = json.dumps({"key": config["key"], "feed": feed, "rows": payload_rows}).encode()
    request = urllib.request.Request(config["url"], data=body, headers={"Content-Type": "application/json"})
    # Apps Script answers a POST with a redirect to where the reply waits; urllib follows it with a GET.
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        reply = json.loads(response.read().decode())
    if not reply.get("ok"):
        raise RuntimeError(f"the sheet said no: {reply.get('error')}")
    return reply


def sync(log_path: pathlib.Path = LOG) -> int:
    """Send every logged set; returns how many the sheet wrote."""
    return post("workouts", rows(log_path))["written"]
