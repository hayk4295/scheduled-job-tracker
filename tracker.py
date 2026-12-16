"""Reconcile recorded scheduled job runs without launching any jobs."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
import json
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class Job:
    name: str
    zone: ZoneInfo
    at: time
    weekdays: frozenset[str]
    grace: timedelta


@dataclass(frozen=True)
class Run:
    start: datetime
    finish: datetime | None
    outcome: str | None


def timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
        value,
    ):
        raise ValueError("timestamps must use ISO 8601 with seconds and an explicit offset or Z")
    return datetime.fromisoformat(value).astimezone(UTC)


def stamp(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value is not None else None


def load_jobs(path: Path) -> dict[str, Job]:
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not isinstance(config.get("jobs"), list):
        raise ValueError("schedule must contain a jobs array")
    jobs = {}
    for number, item in enumerate(config["jobs"], 1):
        prefix = f"schedule job #{number}"
        if not isinstance(item, dict):
            raise ValueError(f"{prefix}: expected an object")
        name, zone, at = (item.get(key) for key in ("name", "timezone", "at"))
        grace = item.get("grace_minutes", 10)
        weekdays = item.get("weekdays", list(DAYS))
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
            raise ValueError(f"{prefix}: invalid name")
        if name in jobs:
            raise ValueError(f"{prefix}: duplicate name {name!r}")
        if not isinstance(zone, str) or not zone:
            raise ValueError(f"{prefix}: timezone is required")
        if not isinstance(at, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at):
            raise ValueError(f"{prefix}: at must use HH:MM (24-hour clock)")
        if type(grace) is not int or not 0 <= grace <= 1440:
            raise ValueError(f"{prefix}: grace_minutes must be an integer between 0 and 1440")
        if not isinstance(weekdays, list) or not weekdays or any(day not in DAYS for day in weekdays):
            raise ValueError(f"{prefix}: weekdays must contain codes mon through sun")
        try:
            zoneinfo = ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"{prefix}: unknown timezone {zone!r} (system IANA timezone data required)") from exc
        jobs[name] = Job(name, zoneinfo, time.fromisoformat(at), frozenset(weekdays), timedelta(minutes=grace))
    if not jobs:
        raise ValueError("schedule has no jobs")
    return jobs


def local_slot(job: Job, day: date) -> datetime | None:
    """Choose the first occurrence at a fold; do not invent times in a gap."""
    wall = datetime.combine(day, job.at)
    valid = set()
    for fold in (0, 1):
        candidate = wall.replace(tzinfo=job.zone, fold=fold).astimezone(UTC)
        if candidate.astimezone(job.zone).replace(tzinfo=None) == wall:
            valid.add(candidate)
    return min(valid) if valid else None


def load_runs(path: Path, jobs: dict[str, Job]) -> dict[tuple[str, datetime], Run]:
    runs = {}
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
                if not isinstance(item, dict):
                    raise ValueError("expected an object")
                name = item.get("job")
                if not isinstance(name, str) or name not in jobs:
                    raise ValueError("unknown job")
                slot, start = (timestamp(item.get(key)) for key in ("scheduled_for", "started_at"))
                local_day = slot.astimezone(jobs[name].zone).date()
                if DAYS[local_day.weekday()] not in jobs[name].weekdays or local_slot(jobs[name], local_day) != slot:
                    raise ValueError("scheduled_for does not match the expected slot; check timezone and schedule")
                finish = timestamp(item["finished_at"]) if item.get("finished_at") is not None else None
                outcome = item.get("outcome")
                if (finish is None and outcome is not None) or (finish is not None and outcome not in ("ok", "failed")):
                    raise ValueError("finished_at and outcome (ok or failed) must be present together")
                if start < slot or (finish is not None and finish < start):
                    raise ValueError("expected scheduled_for <= started_at <= finished_at")
                key = (name, slot)
                if key in runs:
                    raise ValueError("duplicate run for this job and slot")
                runs[key] = Run(start, finish, outcome)
            except ValueError as exc:
                raise ValueError(f"{path.name}:{number}: {exc}") from exc
    return runs


def report(jobs: dict[str, Job], runs: dict[tuple[str, datetime], Run], end: datetime, days: int) -> list[dict]:
    beginning = end - timedelta(days=days)
    rows = []
    for job in jobs.values():
        day = beginning.astimezone(job.zone).date()
        last_day = end.astimezone(job.zone).date()
        while day <= last_day:
            slot = local_slot(job, day) if DAYS[day.weekday()] in job.weekdays else None
            day += timedelta(days=1)
            if slot is None or not beginning <= slot <= end:
                continue
            deadline = slot + job.grace
            run = runs.get((job.name, slot))
            start = run.start if run and run.start <= end else None
            finish = run.finish if start and run and run.finish and run.finish <= end else None
            late = start is not None and start > deadline
            if start is None:
                status = "pending" if end <= deadline else "missing"
            elif finish is None:
                status = "running"
            elif run and run.outcome == "failed":
                status = "failed"
            else:
                status = "late" if late else "ok"
            rows.append({
                "job": job.name,
                "scheduled_for": stamp(slot),
                "scheduled_local": slot.astimezone(job.zone).isoformat(),
                "timezone": job.zone.key,
                "start_deadline": stamp(deadline),
                "status": status,
                "late_start": late,
                "started_at": stamp(start),
                "finished_at": stamp(finish),
            })
    return sorted(rows, key=lambda row: (row["scheduled_for"], row["job"]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schedule", type=Path, help="job schedule JSON")
    parser.add_argument("runs", type=Path, help="recorded runs JSONL")
    parser.add_argument("--as-of", required=True, help="timestamp with offset or Z")
    parser.add_argument("--days", type=int, default=1, help="lookback (1–366 fixed 24-hour periods)")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--strict", action="store_true", help="exit 1 for missing, failed, or late starts")
    args = parser.parse_args()
    if not 1 <= args.days <= 366:
        parser.error("--days must be between 1 and 366")
    try:
        end = timestamp(args.as_of)
        jobs = load_jobs(args.schedule)
        rows = report(jobs, load_runs(args.runs, jobs), end, args.days)
    except (ValueError, OSError, OverflowError) as exc:
        print(f"tracker: {exc}", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps({"as_of": stamp(end), "lookback_days": args.days, "slots": rows}, indent=2))
    else:
        print(f"Scheduled job report as of {stamp(end)}")
        if not rows:
            print("No scheduled slots in the requested window.")
        for row in rows:
            detail = " (late start)" if row["late_start"] and row["status"] != "late" else ""
            print(f'{row["scheduled_local"]} [{row["timezone"]}]  {row["job"]:<22} {row["status"]}{detail}')
    if args.strict and any(row["status"] in ("missing", "failed") or row["late_start"] for row in rows):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
