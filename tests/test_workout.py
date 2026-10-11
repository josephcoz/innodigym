import datetime as dt
import unittest

from innodigym.workout import counted_reps, load_yaml, movements, next_kg, sets_for, week_number


def row(date, exercise, number, kg, reps, sets_planned=3, target=(8, 12)):
    return {"date": date, "exercise": exercise, "set": number, "kg": kg, "reps": reps,
            "sets_planned": sets_planned, "target": list(target)}


class Progression(unittest.TestCase):
    def test_no_history(self):
        self.assertIsNone(next_kg([], "Seated row", 2))

    def test_holds_until_every_set_hits_the_top(self):
        history = [row("2026-10-12", "Seated row", n, 30, reps) for n, reps in ((1, 12), (2, 12), (3, 10))]
        self.assertEqual(next_kg(history, "Seated row", 2), 30)

    def test_steps_up_when_every_set_hits_the_top(self):
        history = [row("2026-10-12", "Seated row", n, 30, 12) for n in (1, 2, 3)]
        self.assertEqual(next_kg(history, "Seated row", 2), 32)

    def test_unfinished_session_does_not_step_up(self):
        history = [row("2026-10-12", "Seated row", n, 30, 12) for n in (1, 2)]
        self.assertEqual(next_kg(history, "Seated row", 2), 30)

    def test_uses_latest_session_only(self):
        history = [row("2026-10-12", "Seated row", n, 30, 12) for n in (1, 2, 3)]
        history += [row("2026-10-14", "Seated row", n, 32, 9) for n in (1, 2, 3)]
        self.assertEqual(next_kg(history, "Seated row", 2), 32)


class Plans(unittest.TestCase):
    def test_week_numbers(self):
        start = dt.date(2026, 10, 12)
        self.assertEqual(week_number(start, dt.date(2026, 10, 10)), 1)
        self.assertEqual(week_number(start, dt.date(2026, 10, 18)), 1)
        self.assertEqual(week_number(start, dt.date(2026, 10, 19)), 2)

    def test_fourth_set_from_week_two(self):
        bench = load_yaml("lift_a")["exercises"][0]
        self.assertEqual((sets_for(bench, 1), sets_for(bench, 2)), (3, 4))

    def test_every_plan_has_six_exercises(self):
        for key in "abc":
            self.assertEqual(len(load_yaml(f"lift_{key}")["exercises"]), 6)

    def test_superset_splits_into_two_movements(self):
        superset = load_yaml("lift_c")["exercises"][3]
        self.assertEqual(movements(superset), ["Curl + triceps pushdown superset: Curl",
                                               "Curl + triceps pushdown superset: Triceps pushdown"])

    def test_counted_reps(self):
        self.assertEqual(counted_reps(10, 10, False), 10)  # bar: both cables move
        self.assertEqual(counted_reps(0, 12, False), 12)   # one handle
        self.assertEqual(counted_reps(10, 8, True), 8)     # each side: the weaker side counts


if __name__ == "__main__":
    unittest.main()
