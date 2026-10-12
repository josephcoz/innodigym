import datetime as dt
import os
import re
import unittest
from unittest import mock

from innodigym.workout import (SOUNDS, PoseTracker, counted_reps, effort_text, expected_travel, keep_awake, load_yaml, movements, next_kg,
                               plan_for_today, praise_for, praise_list, reps_text, sets_done_today, sets_for,
                               started_today, week_number)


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


class EndedEarly(unittest.TestCase):
    """A set closed with End set here is logged and counted, but proves nothing about the weight."""

    def test_it_never_steps_the_weight_up(self):
        history = [row("2026-10-12", "Seated row", n, 30, 12) for n in (1, 2, 3)]
        history[1]["ended_early"] = True  # ended at 5, then the reps were corrected to 12
        self.assertEqual(next_kg(history, "Seated row", 2), 30)

    def test_it_counts_as_a_set_done(self):
        history = [dict(row("2026-10-12", "Seated row", n, 30, 0), ended_early=True) for n in (1, 2)]
        self.assertEqual(sets_done_today(history, "Seated row", dt.date(2026, 10, 12)), 2)
        self.assertEqual(next_kg(history, "Seated row", 2), 30)

    def test_its_cable_travel_is_not_a_range_of_motion(self):
        history = [dict(row("2026-10-12", "Seated row", 1, 30, 12), travel=400),
                   dict(row("2026-10-12", "Seated row", 2, 30, 3), travel=90, ended_early=True)]
        self.assertEqual(expected_travel(history, "Seated row"), 400)


class Schedule(unittest.TestCase):
    schedule = load_yaml("program")["schedule"]
    start = dt.date(2026, 10, 12)

    def plan(self, history, today):
        return plan_for_today(self.schedule, history, today, self.start)

    def test_nothing_is_missed_before_the_program_starts(self):
        self.assertEqual(self.plan([], dt.date(2026, 10, 10)), (None, "Longer ruck, 45–60 min, vest at 20–25 lb.", None))

    def test_second_run_resumes_todays_session(self):
        history = [dict(row("2026-10-13", "Seated row", 1, 30, 12), key="b")]
        self.assertEqual(started_today(history, dt.date(2026, 10, 13)), "b")
        self.assertIsNone(started_today(history, dt.date(2026, 10, 14)))

    def test_lift_days(self):
        for day, key in ((12, "a"), (14, "b"), (16, "c")):  # Mon, Wed, Fri of week 1
            self.assertEqual(self.plan([], dt.date(2026, 10, day))[0], key)

    def test_ruck_day_with_nothing_missed(self):
        history = [dict(row("2026-10-12", "Seated row", 1, 30, 12), key="a")]
        lift, note, missed = self.plan(history, dt.date(2026, 10, 13))
        self.assertEqual((lift, missed), (None, None))
        self.assertIn("Ruck", note)

    def test_offers_a_missed_lift(self):
        self.assertEqual(self.plan([], dt.date(2026, 10, 13))[2], "a")
        history = [dict(row("2026-10-12", "Seated row", 1, 30, 12), key="a")]
        self.assertEqual(self.plan(history, dt.date(2026, 10, 15))[2], "b")

    def test_last_week_does_not_count(self):
        history = [dict(row("2026-10-12", "Seated row", 1, 30, 12), key="a")]
        self.assertEqual(self.plan(history, dt.date(2026, 10, 20))[2], "a")

    def test_sets_done_today(self):
        history = [row("2026-10-12", "Seated row", n, 30, 12) for n in (1, 2)]
        self.assertEqual(sets_done_today(history, "Seated row", dt.date(2026, 10, 12)), 2)
        self.assertEqual(sets_done_today(history, "Seated row", dt.date(2026, 10, 14)), 0)


class Poses(unittest.TestCase):
    """The photo follows the cable: about halfway through each direction, with no flicker."""

    def poses(self, tracker, positions, counted_after=None):
        return [tracker.update(p, rep_counted=counted_after is not None and i >= counted_after)
                for i, p in enumerate(positions)]

    def test_holding_still_stays_on_the_start_photo(self):
        tracker = PoseTracker("long")
        self.assertEqual(set(self.poses(tracker, [600, 590, 605, 598, 610])), {"long"})

    def test_bench_starts_long_and_switches_about_halfway_down(self):
        tracker = PoseTracker("long", expected_travel=400)  # last session the bar travelled 400
        poses = self.poses(tracker, [600, 560, 500, 440, 380, 300, 220, 300, 400, 480, 560, 600], counted_after=7)
        self.assertEqual(poses[:4], ["long"] * 4)        # not yet halfway
        self.assertEqual(poses[5:8], ["short"] * 3)      # bottom of the rep
        self.assertEqual(poses[-2:], ["long"] * 2)       # pressed back up

    def test_curl_starts_short_and_switches_about_halfway_up(self):
        tracker = PoseTracker("short")
        poses = self.poses(tracker, [20, 60, 120, 200, 300, 320, 250, 120, 40, 20], counted_after=6)
        self.assertEqual(poses[:3], ["short"] * 3)
        self.assertEqual(poses[4:6], ["long"] * 2)
        self.assertEqual(poses[-2:], ["short"] * 2)

    def test_no_flicker_around_the_middle(self):
        tracker = PoseTracker("short")
        self.poses(tracker, [0, 300, 0], counted_after=2)
        self.assertEqual(self.poses(tracker, [140, 160, 150, 145, 155], counted_after=0), ["short"] * 5)

    def test_travel_is_remembered_for_next_time(self):
        tracker = PoseTracker("short")
        self.poses(tracker, [10, 200, 410, 30])
        self.assertEqual(tracker.travel, 400)


def mp3_seconds(data: bytes) -> float:
    """How long an mp3 plays, by walking its frames. Fails on anything that is not one."""
    rates = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}  # by MPEG version bits
    kbps = {True: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
            False: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}  # layer III; True is MPEG 1
    at = 0
    if data[:3] == b"ID3":  # a tag in front: its length is four 7-bit bytes
        at = 10 + (data[6] << 21 | data[7] << 14 | data[8] << 7 | data[9])
    seconds, frames = 0.0, 0
    while at + 4 <= len(data):
        head = int.from_bytes(data[at:at + 4], "big")
        version, layer, bitrate, rate, padding = head >> 19 & 3, head >> 17 & 3, head >> 12 & 15, head >> 10 & 3, head >> 9 & 1
        if head >> 21 != 0x7FF or version == 1 or layer != 1 or bitrate in (0, 15) or rate == 3:
            raise ValueError(f"not an mp3 frame at byte {at}")
        samples = 1152 if version == 3 else 576
        at += samples // 8 * kbps[version == 3][bitrate] * 1000 // rates[version][rate] + padding
        seconds += samples / rates[version][rate]
        frames += 1
    if at != len(data) or not frames:
        raise ValueError("the last frame is cut short")
    return seconds


class Praise(unittest.TestCase):
    """The "great job" shown when a session is completed."""

    def test_every_phrase_is_complete(self):
        phrases = praise_list()
        self.assertGreaterEqual(len(phrases), 20)
        for entry in phrases:
            for field in ("text", "say", "language", "lang", "meaning"):
                self.assertTrue(isinstance(entry.get(field), str) and entry[field].strip(), (entry, field))
            self.assertRegex(entry["say"], r"^[A-Za-z][A-Za-z -]*$", entry["text"])  # sayable from plain letters
            self.assertRegex(entry["lang"], r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$", entry["text"])
            self.assertLessEqual(set(entry), {"text", "say", "language", "lang", "meaning", "note", "audio"}, entry["text"])
        self.assertEqual(len({entry["text"] for entry in phrases}), len(phrases))

    def test_every_speaker_button_has_a_real_clip_and_a_credit(self):
        spoken = [entry["audio"] for entry in praise_list() if "audio" in entry]
        self.assertTrue(spoken)
        for audio in spoken:
            self.assertEqual(set(audio), {"file", "kind", "by", "source", "licence"}, audio)
            self.assertTrue(all(isinstance(value, str) and value.strip() for value in audio.values()), audio)
            self.assertRegex(audio["file"], r"^[A-Za-z-]+\.mp3$")
            self.assertIn(audio["kind"], ("human", "voice"))
            if audio["kind"] == "human":  # a person's recording says where it came from
                self.assertRegex(audio["source"], r"^https://")
            else:  # a computer voice says what tools/praise_audio.py makes it with
                self.assertTrue(audio["source"] == "macOS say" or re.match(r"facebook/mms-tts-[a-z]{3}$", audio["source"]), audio)
            seconds = mp3_seconds((SOUNDS / audio["file"]).read_bytes())
            self.assertTrue(0.3 <= seconds <= 6, (audio["file"], seconds))
        # Nothing in the folder that the list does not name, so no clip is kept that nobody approved.
        self.assertEqual(sorted(path.name for path in SOUNDS.iterdir()), sorted(audio["file"] for audio in spoken))

    def test_the_clip_check_refuses_what_is_not_an_mp3(self):
        whole = (SOUNDS / "ja.mp3").read_bytes()
        for broken in (b"", b"RIFF" + bytes(400), whole[:-7]):
            with self.assertRaises(ValueError):
                mp3_seconds(broken)

    def test_a_new_phrase_each_session_and_the_same_one_all_day(self):
        phrases, history, picked = praise_list(), [], []
        for n in range(len(phrases) + 1):
            today = dt.date(2026, 10, 12) + dt.timedelta(days=2 * n)
            pick = praise_for(history, today)
            history.append(row(today.isoformat(), "Seated row", 1, 30, 12))
            self.assertEqual(praise_for(history, today), pick)  # a refresh or a resume shows it again
            picked.append(pick["text"])
        self.assertEqual(len(set(picked[:-1])), len(phrases))  # no repeats until the list has gone round
        self.assertEqual(picked[-1], picked[0])


class ScreenStaysOn(unittest.TestCase):
    def test_it_is_tied_to_this_process(self):
        with mock.patch("subprocess.Popen") as popen:
            self.assertIs(keep_awake(), popen.return_value)
        # -d keeps the display on; -w ends it with the workout, however the workout ends
        popen.assert_called_once_with(["/usr/bin/caffeinate", "-d", "-i", "-w", str(os.getpid())])

    def test_without_caffeinate_the_session_still_runs(self):
        with mock.patch("subprocess.Popen", side_effect=FileNotFoundError):
            self.assertIsNone(keep_awake())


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

    def test_every_machine_movement_has_cable_poses(self):
        from innodigym.workout import poses_for
        for key in "abc":
            for exercise in load_yaml(f"lift_{key}")["exercises"]:
                for name in movements(exercise):
                    poses = poses_for(name)
                    if exercise.get("timed_seconds"):
                        self.assertIsNone(poses, name)  # off the machine: no cable to follow
                        continue
                    self.assertIn(poses["start"], ("short", "long"), name)
                    self.assertNotEqual(poses["short"], poses["long"], name)

    def test_nothing_pulls_sideways_or_down(self):
        banned = ("seated row", "pulldown", "pushdown", "face pull", "reverse crunch", "cable crunch")
        for key in "abc":
            for exercise in load_yaml(f"lift_{key}")["exercises"]:
                self.assertFalse(any(word in exercise["name"].lower() for word in banned), exercise["name"])

    def test_every_movement_has_pictures(self):
        import json
        from innodigym.workout import ROOT
        index = json.loads((ROOT / "pictures" / "index.json").read_text())
        for key in "abc":
            for exercise in load_yaml(f"lift_{key}")["exercises"]:
                for name in movements(exercise):
                    self.assertIn(name, index)
                    for picture in index[name]["images"]:
                        self.assertTrue((ROOT / "pictures" / picture).exists(), picture)

    def test_every_non_standard_mode_has_a_callout(self):
        from innodigym.device import MODES
        callouts = load_yaml("program")["callouts"]
        for mode in MODES:
            if mode != "standard":
                self.assertTrue(callouts[mode]["title"] and callouts[mode]["cue"], mode)

    def test_superset_splits_into_two_movements(self):
        superset = load_yaml("lift_c")["exercises"][3]
        self.assertEqual(movements(superset), ["Curl + overhead triceps extension superset: Curl",
                                               "Curl + overhead triceps extension superset: Overhead triceps extension"])

    def test_targets(self):
        self.assertEqual(reps_text(8, 12), "8–12")
        self.assertEqual(reps_text(10, 10), "10")
        self.assertIn("2–3", effort_text(1))
        self.assertIn("1–2", effort_text(2))

    def test_counted_reps(self):
        self.assertEqual(counted_reps(10, 10, False), 10)  # bar: both cables move
        self.assertEqual(counted_reps(0, 12, False), 12)   # one handle
        self.assertEqual(counted_reps(10, 8, True), 8)     # each side: the weaker side counts


if __name__ == "__main__":
    unittest.main()
