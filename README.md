# Scheduled Job Tracker

A small offline way to answer an on-call question: **did each batch job actually start when expected?** The tracker reconciles a schedule with recorded observations. It never schedules jobs, opens network connections, or runs any commands from the input.

Requires Python 3.11+ and system IANA timezone data (for example, available on most Linux distributions via the `tzdata` system package). No Python dependencies.

## Run the lab

```sh
python tracker.py schedule.example.json runs.example.jsonl --as-of 2026-12-15T11:05:00+04:00
python tracker.py schedule.example.json runs.example.jsonl --as-of 2026-12-15T07:05:00Z --json
python -m unittest discover -v
```

The synthetic report contains five jobs:

| Job | What to expect |
| --- | --- |
| `daily-invoice-export` | `ok`: started within five minutes and completed successfully |
| `search-index-build` | `late`: succeeded, but started 13 minutes after its scheduled time on a 10-minute grace period |
| `backup-catalog` | `failed`: started on time, then reported failure |
| `billing-reconciliation` | `missing`: no visible start after the deadline |
| `report-notification` | `pending`: no visible start yet, but still within its grace period |

## Input and interpretation

- The schedule is a JSON object with a `jobs` array. A job has a unique `name`, IANA `timezone`, `at` in local `HH:MM`, optional `grace_minutes` (default 10), and optional `weekdays` (codes `mon` through `sun`; default every day).
- Each recorded run is one JSON object per line: `job`, `scheduled_for`, `started_at`, and optionally the pair `finished_at` and `outcome` (`ok` or `failed`). Use ISO 8601 times with seconds and a UTC offset or `Z`. The scheduled time is a join key, not inferred from the start time. Records with unknown jobs, off-schedule keys, duplicate attempts or inconsistent times are input errors.
- `--as-of` is mandatory. A start or finish after that instant is hidden; a visible start without a visible finish is `running`. Grace is a **start** deadline and inclusive. A failed or running job can separately have a true `late_start` flag.
- `--days` gives an inclusive lookback in fixed 24-hour periods, not calendar days. At spring-forward a nonexistent wall-clock slot is skipped; at fall-back the first occurrence is used. Compare this policy with your scheduler before applying it outside the lab.
- Exit codes: 0 for a successful report, 2 for invalid inputs, and with `--strict`, 1 if any job is missing, failed or started late. The report is still written on strict exit 1.

## Practice

Run at `2026-12-15T09:10:00+04:00` and then at `09:15:00+04:00` on the same date. Explain why the search index is first **pending** and then **running with a late start**, even though the fixture already contains its final result. Then add a synthetic successful on-time billing run to a copy of the JSONL and explain why only its slot changes in the original 11:05 report.

## Boundaries

Each job has at most one slot per local day and one recorded attempt per slot. The tracker does not implement cron expressions, reconcile retries, check completion deadlines, discover runs, or create alerts. Its results only reflect the supplied schedule and log.
