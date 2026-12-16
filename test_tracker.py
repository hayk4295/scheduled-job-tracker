import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


class TrackerCLI(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.schedule = Path(directory.name) / "schedule.json"
        self.runs = Path(directory.name) / "runs.jsonl"
        self.schedule.write_text((HERE / "schedule.example.json").read_text())
        self.runs.write_text((HERE / "runs.example.jsonl").read_text())

    def invoke(self, at, *flags):
        return subprocess.run(
            [sys.executable, str(HERE / "tracker.py"), str(self.schedule), str(self.runs),
             "--as-of", at, "--json", *flags],
            capture_output=True, text=True, check=False,
        )

    def rows(self, at, *flags):
        proc = self.invoke(at, *flags)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)["slots"]

    def single_job(self, *, zone="Asia/Yerevan", at="09:00", weekdays=None):
        job = {"name": "check", "timezone": zone, "at": at, "grace_minutes": 5}
        if weekdays is not None:
            job["weekdays"] = weekdays
        self.schedule.write_text(json.dumps({"jobs": [job]}))
        self.runs.write_text("")

    def write_runs(self, *rows):
        self.runs.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def test_example_covers_five_statuses_and_utc_match(self):
        rows = self.rows("2026-12-15T11:05:00+04:00")
        self.assertEqual([row["status"] for row in rows], ["ok", "late", "failed", "missing", "pending"])
        self.assertEqual(rows[0]["scheduled_for"], "2026-12-15T04:00:00Z")
        self.assertEqual(rows[0]["timezone"], "Asia/Yerevan")

    def test_strict_signals_problems_with_report_still_present(self):
        proc = self.invoke("2026-12-15T11:05:00+04:00", "--strict")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(len(json.loads(proc.stdout)["slots"]), 5)

    def test_no_hindsight_before_future_start_and_completion(self):
        def search_index_at(at):
            return next(row for row in self.rows(at) if row["job"] == "search-index-build")

        row = search_index_at("2026-12-15T05:11:00Z")
        self.assertEqual(row["status"], "missing")
        self.assertIsNone(row["started_at"])
        row = search_index_at("2026-12-15T05:15:00Z")
        self.assertEqual(row["status"], "running")
        self.assertTrue(row["late_start"])
        self.assertIsNone(row["finished_at"])

    def test_deadline_is_inclusive(self):
        self.single_job()
        self.assertEqual(self.rows("2026-12-15T05:05:00Z")[0]["status"], "pending")
        self.assertEqual(self.rows("2026-12-15T05:05:01Z")[0]["status"], "missing")
        self.write_runs({"job": "check", "scheduled_for": "2026-12-15T05:00:00Z",
                         "started_at": "2026-12-15T05:05:00Z"})
        row = self.rows("2026-12-15T05:06:00Z")[0]
        self.assertEqual(row["status"], "running")
        self.assertFalse(row["late_start"])

    def test_failed_late_run_retains_both_signals(self):
        self.single_job()
        self.write_runs({"job": "check", "scheduled_for": "2026-12-15T05:00:00Z",
                         "started_at": "2026-12-15T05:06:00Z", "finished_at": "2026-12-15T05:08:00Z",
                         "outcome": "failed"})
        row = self.rows("2026-12-15T05:09:00Z")[0]
        self.assertEqual(row["status"], "failed")
        self.assertTrue(row["late_start"])

    def test_spring_forward_gap_is_not_counted_missing(self):
        self.single_job(zone="America/New_York", at="02:30")
        rows = self.rows("2026-03-08T12:00:00Z", "--days", "2")
        self.assertEqual([row["scheduled_for"] for row in rows], ["2026-03-07T07:30:00Z"])

    def test_fall_back_uses_first_occurrence_only(self):
        self.single_job(zone="America/New_York", at="01:30")
        rows = self.rows("2026-11-01T12:00:00Z")
        self.assertEqual([row["scheduled_for"] for row in rows], ["2026-11-01T05:30:00Z"])
        self.assertTrue(rows[0]["scheduled_local"].endswith("-04:00"))

    def test_weekday_schedule_filters_weekend(self):
        self.single_job(weekdays=["mon"])
        rows = self.rows("2026-12-14T08:00:00Z", "--days", "3")
        self.assertEqual([row["scheduled_for"] for row in rows], ["2026-12-14T05:00:00Z"])

    def test_duplicate_or_off_schedule_rows_are_input_errors(self):
        entry = {"job": "check", "scheduled_for": "2026-12-15T05:00:00Z",
                 "started_at": "2026-12-15T05:01:00Z"}
        self.single_job()
        self.write_runs(entry, entry)
        proc = self.invoke("2026-12-15T05:04:00Z")
        self.assertEqual((proc.returncode, proc.stdout), (2, ""))
        self.assertIn("runs.jsonl:2: duplicate", proc.stderr)
        entry["scheduled_for"] = "2026-12-15T04:59:00Z"
        self.write_runs(entry)
        proc = self.invoke("2026-12-15T05:04:00Z")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("scheduled_for does not match", proc.stderr)

    def test_invalid_offset_rejected_as_written(self):
        proc = self.invoke("2026-12-15T05:04:00+00:99")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("explicit offset", proc.stderr)

    def test_naive_as_of_rejected(self):
        proc = self.invoke("2026-12-15T05:04:00")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("explicit offset", proc.stderr)


if __name__ == "__main__":
    unittest.main()
