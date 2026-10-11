"""The note on the congratulations screen: each rule fires on its numbers and stays quiet just short of them."""

import datetime as dt
import json
import pathlib
import tempfile
import unittest

from innodigym import analysis
from innodigym.analysis import insights, load_of, session_facts, top_insight

MON, WED, FRI = dt.date(2026, 10, 12), dt.date(2026, 10, 14), dt.date(2026, 10, 16)
WEEK = dt.timedelta(days=7)
BENCH, SQUAT, CRUNCH = "Bench press (long bar)", "Split squats", "Bicycle crunches"
PLAN = {"name": "Lift A: Chest & Shoulders", "exercises": [
    {"name": BENCH, "sets": 3, "reps": [8, 12]},
    {"name": SQUAT, "sets": 2, "reps": [8, 12], "per_side": True},
    {"name": CRUNCH, "sets": 3, "timed_seconds": 60},
]}
PROGRAM = {"start_date": MON, "step_kg": 2, "rest_seconds": 90,
           "schedule": {"mon": {"lift": "a"}, "tue": {"note": "Ruck"}, "wed": {"lift": "b"}, "fri": {"lift": "c"}}}


def row(day, exercise, number, kg, reps, key="a", sets_planned=3, target=(8, 12), **extra):
    return {"date": day.isoformat(), "key": key, "session": "Lift", "exercise": exercise, "set": number,
            "sets_planned": sets_planned, "kg": kg, "mode": "standard", "reps": reps, "reps_left": reps,
            "reps_right": reps, "target": list(target) if target else None, **extra}


def bench(day, reps, kg=26, **extra):
    return [row(day, BENCH, number, kg, count, **extra) for number, count in enumerate(reps, 1)]


def crunches(day, reps):
    return [row(day, CRUNCH, number, 0, count, mode="timed", target=None, reps_left=0, reps_right=0)
            for number, count in enumerate(reps, 1)]


def notes(history, today=MON):
    return insights(session_facts(history, set(), PLAN, PROGRAM, today))


def kinds(history, today=MON):
    return [note["kind"] for note in notes(history, today)]


def top(history, today=MON):
    note = top_insight(session_facts(history, set(), PLAN, PROGRAM, today))
    return (note["kind"], note["headline"], note["detail"])


class Rules(unittest.TestCase):
    def test_too_heavy(self):
        history = bench(MON, [12]) + [row(MON, BENCH, 2, 26, 6, ended_early=True), row(MON, BENCH, 3, 26, 5, ended_early=True)]
        self.assertEqual(top(history), ("too_heavy", "Bench press: 26 kg is heavy for now",
                                        "2 of 3 sets came in under 8. Try 24 kg next time."))
        history.append(row(MON, BENCH, 4, 26, 0, sets_planned=4, ended_early=True))  # a skipped set is not one of them
        self.assertEqual(top(history)[2], "2 of 3 sets came in under 8. Try 24 kg next time.")

    def test_one_short_set_or_a_skipped_one_is_not_too_heavy(self):
        history = bench(MON, [12, 12]) + [row(MON, BENCH, 3, 26, 5, ended_early=True)]
        self.assertNotIn("too_heavy", kinds(history))
        history = bench(MON, [12]) + [row(MON, BENCH, 2, 26, 5, ended_early=True), row(MON, BENCH, 3, 26, 0, ended_early=True)]
        self.assertNotIn("too_heavy", kinds(history))

    def test_new_best(self):
        history = bench(MON, [10, 10, 9]) + bench(MON + WEEK, [9, 9, 8], kg=28)
        self.assertEqual(top(history, MON + WEEK), ("new_best", "Bench press: new best at 28 kg",
                                                    "Up from 26 kg, every set in range."))

    def test_no_new_best_without_every_set_in_range_or_on_a_first_session(self):
        history = bench(MON, [10, 10, 9]) + bench(MON + WEEK, [9, 9], kg=28) + [
            row(MON + WEEK, BENCH, 3, 28, 6, ended_early=True)]
        self.assertNotIn("new_best", kinds(history, MON + WEEK))
        self.assertNotIn("new_best", kinds(bench(MON, [10, 10, 9])))

    def test_too_heavy_comes_before_a_new_best(self):
        squats = [row(MON + WEEK, SQUAT, n, 8, 5, sets_planned=2, ended_early=True) for n in (1, 2)]
        history = bench(MON, [10, 10, 9]) + bench(MON + WEEK, [9, 9, 8], kg=28) + squats
        self.assertEqual(kinds(history, MON + WEEK)[:2], ["too_heavy", "new_best"])

    def test_week_complete(self):
        week = bench(MON, [10, 10, 9]) + bench(WED, [10, 10, 9], key="b") + bench(FRI, [10, 10, 9], key="c")
        self.assertEqual(top(week, FRI)[:2], ("week_complete", "Week 1 done: all 3 lifts"))
        self.assertEqual(top(week, FRI)[2], "Every lift on the schedule, done.")
        second = [dict(entry, date=(dt.date.fromisoformat(entry["date"]) + WEEK).isoformat()) for entry in week]
        self.assertEqual(top(week + second, FRI + WEEK)[1:],
                         ("Week 2 done: all 3 lifts", "6 sessions in a row without a miss."))

    def test_a_missed_lift_is_not_a_complete_week(self):
        history = bench(MON, [10, 10, 9]) + bench(FRI, [10, 10, 9], key="c")
        self.assertNotIn("week_complete", kinds(history, FRI))
        facts = session_facts(history, set(), PLAN, PROGRAM, FRI)
        self.assertEqual((facts["week_progress"]["lifts_done"], facts["streak"]), (2, 1))

    def test_moving_up(self):
        self.assertEqual(top(bench(MON, [12, 12, 12])),
                         ("moving_up", "Bench press: up to 28 kg next time", "Every set hit 12 at 26 kg."))
        squats = [row(MON, SQUAT, n, 8, 12, sets_planned=2) for n in (1, 2)]
        self.assertEqual(top(bench(MON, [12, 12, 12]) + squats)[1:],
                         ("2 lifts move up next time", "Bench press 28 kg · Split squats 10 kg"))
        self.assertNotIn("moving_up", kinds(bench(MON, [12, 12, 11])))

    def test_more_reps(self):
        history = bench(MON, [10, 9, 8]) + bench(MON + WEEK, [11, 10, 9])
        self.assertEqual(top(history, MON + WEEK), ("more_reps", "Bench press: 3 more reps than last time",
                                                    "30 at 26 kg, up from 27."))
        history = crunches(MON, [20, 20, 20]) + crunches(MON + WEEK, [22, 21, 21])
        self.assertEqual(top(history, MON + WEEK)[1:], ("Bicycle crunches: 4 more reps than last time",
                                                        "64 across 3 rounds, up from 60."))

    def test_more_reps_compares_like_for_like(self):
        fourth_set = bench(MON, [10, 9, 8]) + bench(MON + WEEK, [11, 10, 9, 8], sets_planned=4)  # week 2 adds a set
        self.assertEqual(top(fourth_set, MON + WEEK)[1:], ("Bench press: 3 more reps than last time",
                                                           "30 over the first 3 sets at 26 kg, up from 27."))
        self.assertNotIn("more_reps", kinds(bench(MON, [10, 9, 8]) + bench(MON + WEEK, [9, 9, 8, 8], sets_planned=4),
                                            MON + WEEK))  # 34 reps against 27, but only by doing one more set

    def test_more_reps_needs_the_same_weight_and_as_many_sets(self):
        self.assertNotIn("more_reps", kinds(bench(MON, [10, 9, 8]) + bench(MON + WEEK, [11, 10, 9], kg=24), MON + WEEK))
        self.assertNotIn("more_reps", kinds(bench(MON, [8, 8, 8]) + bench(MON + WEEK, [12, 12]), MON + WEEK))
        self.assertNotIn("more_reps", kinds(bench(MON, [10, 9, 8]) + bench(MON + WEEK, [10, 9, 8]), MON + WEEK))

    def test_nearly_there(self):
        self.assertEqual(top(bench(MON, [12, 12, 10])),
                         ("nearly_there", "Bench press: 2 reps from moving up",
                          "12, 12, 10 at 26 kg. Every set at 12 takes it to 28 kg."))
        self.assertNotIn("nearly_there", kinds(bench(MON, [12, 11, 9])))  # four short

    def test_uneven_sides(self):
        def squats(left, right):
            return [row(MON, SQUAT, n, 8, min(left, right), sets_planned=2, reps_left=left, reps_right=right) for n in (1, 2)]

        self.assertEqual(top(squats(10, 8)), ("uneven_sides", "Split squats: right side is behind",
                                              "Left 20, right 16. Start with the right next time."))
        self.assertNotIn("uneven_sides", kinds([squats(10, 9)[0], squats(10, 10)[1]]))  # one rep apart
        self.assertNotIn("uneven_sides", kinds(bench(MON, [10, 9, 8], reps_right=0)))  # one handle, not two sides

    def test_fading(self):
        self.assertEqual(top(bench(MON, [12, 9, 7])), ("fading", "Bench press faded: 12, 9, 7",
                                                       "A longer rest between sets may hold the reps up."))
        rushed = [dict(entry, gap_seconds=50) if entry["set"] > 1 else entry for entry in bench(MON, [12, 9, 7])]
        self.assertEqual(top(rushed)[2], "Rests averaged 0:50 against 1:30 planned.")
        self.assertNotIn("fading", kinds(bench(MON, [12, 10, 9])))

    def test_rest_taken(self):
        def session(gap):
            rows = bench(MON, [10, 10, 9]) + [row(MON, SQUAT, n, 8, 10, sets_planned=2) for n in (1, 2)]
            return [dict(entry, gap_seconds=gap) if entry["set"] > 1 else entry for entry in rows]

        self.assertIn(("rest", "Rests ran long: 3:20 on average", "The plan is 1:30."),
                      [(n["kind"], n["headline"], n["detail"]) for n in notes(session(200))])
        self.assertIn("Rests ran short: 0:40 on average", [n["headline"] for n in notes(session(40))])
        self.assertNotIn("rest", kinds(session(120)))
        self.assertNotIn("rest", kinds(session(200)[:3]))  # two rests are not enough to say

    def test_baseline_then_totals(self):
        self.assertEqual(top(bench(MON, [10, 10, 9])), ("baseline", "Baselines set for Lift A",
                                                        "3 sets logged. Next time there are numbers to beat."))
        history = bench(MON, [10, 10, 9]) + bench(MON + WEEK, [10, 10, 9])
        self.assertEqual(top(history, MON + WEEK), ("totals", "3 sets, 29 reps",
                                                    "1,508 kg lifted. Level with the last Lift A."))
        history = bench(MON, [10, 10, 10]) + bench(MON + WEEK, [9, 9, 9])
        self.assertEqual(top(history, MON + WEEK)[2], "1,404 kg lifted. Down 10% on the last Lift A.")

    def test_there_is_always_a_note_unless_nothing_was_done(self):
        self.assertEqual(kinds(bench(MON, [10, 10, 9]))[-1], "totals")
        self.assertIsNone(top_insight(session_facts([], set(), PLAN, PROGRAM, MON)))
        skipped = [row(MON, BENCH, 1, 26, 0, ended_early=True)]
        self.assertIsNone(top_insight(session_facts(skipped, {BENCH}, PLAN, PROGRAM, MON)))


class Facts(unittest.TestCase):
    def test_the_weight_is_per_cable(self):
        self.assertEqual(load_of(row(MON, BENCH, 1, 26, 10)), 520)  # a bar moves both cables
        self.assertEqual(load_of(row(MON, "Lateral raises (one handle)", 1, 5, 12, reps_left=0)), 60)

    def test_facts_are_plain_data(self):
        history = bench(MON, [10, 10, 9]) + crunches(MON, [20, 18, 17])
        facts = session_facts(history, {SQUAT}, PLAN, PROGRAM, MON)
        self.assertEqual(json.loads(json.dumps(facts)), facts)
        self.assertEqual((facts["sets"], facts["reps"], facts["sets_planned"]), (6, 84, 8))
        self.assertEqual(facts["exercises_skipped"], [SQUAT])
        self.assertIsNone(facts["minutes"])  # rows from before times were recorded

    def test_session_length_from_recorded_times(self):
        history = bench(MON, [10, 10, 9])
        history[0]["started_at"], history[-1]["ended_at"] = "2026-10-12T06:30:05", "2026-10-12T07:12:40"
        self.assertEqual(session_facts(history, set(), PLAN, PROGRAM, MON)["minutes"], 43)

    def test_review_reads_a_log_with_the_real_plans(self):
        with tempfile.TemporaryDirectory() as folder:
            log = pathlib.Path(folder) / "sessions.jsonl"
            self.assertIsNone(analysis.review(log))
            rows = [row(MON, "Flat bench press (long bar)", n, 26, 12) for n in (1, 2, 3)]
            log.write_text("".join(json.dumps(entry) + "\n" for entry in rows))
            facts, found = analysis.review(log)
            self.assertEqual((facts["date"], facts["lift_short"], found[0]["kind"]), ("2026-10-12", "Lift A", "moving_up"))
            self.assertIsNone(analysis.review(log, WED))


if __name__ == "__main__":
    unittest.main()
