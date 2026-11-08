"""Rows for the Coach log sheet: the numbers a reader needs, worked out the way the app means them."""

import datetime as dt
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from innodigym import coach_feed

START = dt.date(2026, 10, 12)
BAR = {"date": "2026-10-16", "key": "c", "session": "Lift C: Upper Mix + Legs", "exercise": "Incline press (bench ~30°)",
       "set": 2, "sets_planned": 3, "kg": 21, "mode": "standard", "reps": 12, "reps_left": 12, "reps_right": 12,
       "target": [8, 12], "started_at": "2026-10-16T15:20:05", "ended_at": "2026-10-16T15:20:40",
       "loaded_seconds": 33.0, "gap_seconds": 95}


class SheetRow(unittest.TestCase):
    def test_bar_set(self):
        row = coach_feed.sheet_row(BAR, START)
        self.assertEqual(row["id"], "2026-10-16|Incline press (bench ~30°)|2")
        self.assertEqual((row["weekday"], row["program_week"]), ("Fri", 1))
        self.assertEqual((row["cables"], row["total_kg_moved"], row["result"]), (2, 21 * 12 * 2, "top"))
        self.assertEqual((row["started"], row["ended"], row["seconds_per_rep"]), ("15:20", "15:20", 2.8))
        self.assertEqual(row["rest_before_seconds"], 95)

    def test_one_arm_short_set(self):
        row = coach_feed.sheet_row({**BAR, "reps": 6, "reps_left": 6, "reps_right": 0, "ended_early": True,
                                    "date": "2026-10-19"}, START)
        self.assertEqual((row["cables"], row["result"], row["ended_early"], row["program_week"]), (1, "under", True, 2))

    def test_timed_round(self):
        row = coach_feed.sheet_row({**BAR, "exercise": "Bicycle crunches", "mode": "timed", "kg": 0, "reps": 50,
                                    "reps_left": 0, "reps_right": 0, "target": None, "seconds": 60,
                                    "loaded_seconds": None}, START)
        self.assertEqual((row["kg_per_cable"], row["cables"], row["total_kg_moved"], row["result"]), ("", "", "", ""))
        self.assertEqual(row["timed_seconds"], 60)

    def test_reconstructed_row_without_times(self):
        bare = {key: BAR[key] for key in ("date", "key", "session", "exercise", "set", "sets_planned", "kg", "mode",
                                          "reps", "reps_left", "reps_right", "target")}
        row = coach_feed.sheet_row(bare, START)
        self.assertEqual((row["started"], row["seconds_under_load"], row["seconds_per_rep"]), ("", "", ""))


class Post(unittest.TestCase):
    def test_no_url_yet_refuses_before_sending(self):
        with tempfile.TemporaryDirectory() as folder:
            config = pathlib.Path(folder) / "config.json"
            config.write_text(json.dumps({"url": None, "key": "k"}))
            with mock.patch("urllib.request.urlopen") as urlopen, self.assertRaises(RuntimeError):
                coach_feed.post("workouts", [], config)
            urlopen.assert_not_called()

    def test_sheet_refusal_raises(self):
        with tempfile.TemporaryDirectory() as folder:
            config = pathlib.Path(folder) / "config.json"
            config.write_text(json.dumps({"url": "https://example.invalid/exec", "key": "k"}))
            reply = mock.MagicMock()
            reply.__enter__.return_value.read.return_value = b'{"ok": false, "error": "wrong key"}'
            with mock.patch("urllib.request.urlopen", return_value=reply), self.assertRaises(RuntimeError):
                coach_feed.post("workouts", [], config)


if __name__ == "__main__":
    unittest.main()
