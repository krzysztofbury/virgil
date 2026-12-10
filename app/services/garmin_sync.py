"""Garmin data into the wearable tables (ADR 0047): the work of one `garmin_sync` job.

Each day is read on the Garmin pool and written before the next one is read,
newest first, so a throttle halfway through a backfill keeps the days already
read and no write waits on the network. A group Garmin could not answer keeps
the columns it already filled. Fitness readings are read at most once a
calendar day and stored only when they are new or changed.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache

from app.db import get_setting, set_setting
from app.services.garmin import mark_needs_reconnect, on_garmin_pool, open_session
from app.services.garmin_client import (
    DAILY_GROUPS,
    GarminTokenRefused,
    GarminUnavailable,
    read_day,
    read_fitness,
    read_workouts,
)

logger = logging.getLogger(__name__)

BACKFILL_DAYS = 90
ROUTINE_DAYS = 3
FITNESS_DAY_SETTING = "garmin_fitness_last_day"

_DAILY_COLUMNS: tuple[str, ...] = tuple(column for columns in DAILY_GROUPS.values() for column in columns)
_WORKOUT_COLUMNS = (
    "date",
    "activity",
    "start_datetime",
    "end_datetime",
    "duration_minutes",
    "distance_meters",
    "calories",
    "avg_hr",
    "max_hr",
    "aerobic_effect",
    "anaerobic_effect",
    "training_load",
    "perceived_effort",
    "feel",
)
_AVERAGED_MONTHLY = (
    "sleep_score",
    "readiness_score",
    "sleep_hours",
    "deep_sleep_hours",
    "rem_sleep_hours",
    "resting_hr",
    "lowest_hr",
    "hrv_avg",
)
_SUMMED_MONTHLY = ("stress_high_min", "stress_low_min", "stress_rest_min")


class GarminNotConnected(RuntimeError):
    """No Garmin tokens to sync with, or Garmin refused them and the account has to connect again."""


@dataclass(frozen=True)
class GarminSyncResult:
    days: int
    failed_groups: tuple[str, ...]
    workouts_synced: bool
    fitness: str

    @property
    def complete(self) -> bool:
        return not self.failed_groups and self.workouts_synced and self.fitness != "partial"


@lru_cache(maxsize=16)  # Why: at most 2^4 group subsets exist.
def _daily_upsert_sql(ok_groups: tuple[str, ...]) -> str:
    updated = [column for group in ok_groups for column in DAILY_GROUPS[group]]
    columns = ", ".join(("date", "source", *_DAILY_COLUMNS))
    placeholders = ", ".join("?" for _ in _DAILY_COLUMNS)
    updates = ", ".join(f"{column}=excluded.{column}" for column in updated)
    return (
        f"INSERT INTO wearable_daily ({columns}) VALUES (?, 'garmin', {placeholders}) "
        f"ON CONFLICT(date, source) DO UPDATE SET {updates}"
    )


async def _write_day(db, day) -> bool:
    if not day.ok_groups or all(day.values.get(column) is None for column in _DAILY_COLUMNS):
        return False
    ok_groups = tuple(group for group in DAILY_GROUPS if group in day.ok_groups)
    await db.execute(_daily_upsert_sql(ok_groups), (day.date, *(day.values.get(c) for c in _DAILY_COLUMNS)))
    await db.commit()
    return True


async def _write_workouts(db, workouts: list[dict]) -> None:
    columns = ", ".join(("source", "source_id", *_WORKOUT_COLUMNS))
    placeholders = ", ".join("?" for _ in _WORKOUT_COLUMNS)
    updates = ", ".join(f"{column}=excluded.{column}" for column in _WORKOUT_COLUMNS)
    for workout in workouts:
        await db.execute(
            f"INSERT INTO wearable_workouts ({columns}) VALUES ('garmin', ?, {placeholders}) "
            f"ON CONFLICT(source, source_id) DO UPDATE SET {updates}",
            (workout["source_id"], *(workout[column] for column in _WORKOUT_COLUMNS)),
        )


async def _write_fitness(db, day: str, readings) -> int:
    stored = 0
    for metric, reading in readings.items():
        latest = await db.execute_fetchall(
            "SELECT value, label FROM wearable_fitness WHERE source = 'garmin' AND metric = ? AND date <= ? "
            "ORDER BY date DESC LIMIT 1",
            (metric, day),
        )
        if latest and (latest[0]["value"], latest[0]["label"]) == (reading.value, reading.label):
            continue
        await db.execute(
            """INSERT INTO wearable_fitness (date, source, metric, value, label) VALUES (?, 'garmin', ?, ?, ?)
            ON CONFLICT(date, source, metric) DO UPDATE SET value = excluded.value, label = excluded.label""",
            (day, metric, reading.value, reading.label),
        )
        stored += 1
    return stored


async def _write_months(db, months: set[str]) -> None:
    for month in sorted(months):
        rows = [
            dict(row)
            for row in await db.execute_fetchall(
                "SELECT * FROM wearable_daily WHERE source = 'garmin' AND date LIKE ?", (f"{month}%",)
            )
        ]
        if not rows:
            continue
        values: dict[str, float | None] = {}
        for column in _AVERAGED_MONTHLY:
            present = [row[column] for row in rows if row[column] is not None]
            values[column] = round(sum(present) / len(present), 1) if present else None
        for column in _SUMMED_MONTHLY:
            present = [row[column] for row in rows if row[column] is not None]
            values[column] = round(sum(present), 1) if present else None
        steps = [row["steps"] for row in rows if row["steps"] is not None]
        values["steps"] = round(sum(steps) / len(steps)) if steps else None
        columns = tuple(values)
        await db.execute(
            f"INSERT INTO wearable_monthly (month, source, {', '.join(columns)}) "
            f"VALUES (?, 'garmin', {', '.join('?' for _ in columns)}) "
            f"ON CONFLICT(month, source) DO UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in columns)}",
            (month, *values.values()),
        )


async def sync_garmin(db, days_back: int, *, today: date | None = None) -> GarminSyncResult:
    """Read the last `days_back` days, today included, plus workouts and today's fitness readings."""
    from app.services.oura_api import _auto_populate_experiments

    session = await open_session(db)
    if session is None:
        raise GarminNotConnected(GarminNotConnected.__doc__)
    today = today or date.today()
    days = [(today - timedelta(days=offset)).isoformat() for offset in range(days_back)]
    try:
        written: list[str] = []
        failed: set[str] = set()
        for day in days:
            result = await on_garmin_pool(read_day, session, day)
            failed |= set(DAILY_GROUPS) - result.ok_groups
            if await _write_day(db, result):
                written.append(day)

        workouts_synced = True
        try:
            workouts = await on_garmin_pool(read_workouts, session, days[-1], days[0])
        except GarminUnavailable as error:
            logger.warning("Garmin workouts not synced: %s", error)
            workouts, workouts_synced = [], False

        fitness = "skipped"
        if await get_setting(db, FITNESS_DAY_SETTING, "") != days[0]:
            readings, answered = await on_garmin_pool(read_fitness, session, days[0])
            await _write_fitness(db, days[0], readings)
            await set_setting(db, FITNESS_DAY_SETTING, days[0])
            fitness = "fetched" if answered else "partial"
    except GarminTokenRefused:
        await mark_needs_reconnect(db)
        raise GarminNotConnected(GarminNotConnected.__doc__) from None

    if failed:
        logger.warning("Garmin sync partial: groups unanswered on some days: %s", sorted(failed))
    await _write_workouts(db, workouts)
    await _write_months(db, {day[:7] for day in written})
    await _auto_populate_experiments(db)
    await db.execute(
        "UPDATE integrations SET last_sync_at = ? WHERE provider = 'garmin'", (datetime.now(UTC).isoformat(),)
    )
    await db.commit()
    return GarminSyncResult(
        days=len(written),
        failed_groups=tuple(sorted(failed)),
        workouts_synced=workouts_synced,
        fitness=fitness,
    )
