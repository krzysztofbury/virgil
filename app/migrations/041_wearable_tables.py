"""Wearable data in source-neutral tables, with every Oura row moved in (ADR 0047).

`wearable_daily`, `wearable_fitness`, `wearable_workouts` and `wearable_monthly`
hold each device's data in shared columns, and every row names its source.
The Oura rows keep their ids, and an Oura workout keeps its id as `source_id`,
since `experiment_entries.source_ref` names it and `uq_entry_source`
deduplicates on it. Oura counts stress in seconds; the neutral columns hold
minutes. The old tables are dropped, so the move is one-way.
"""

import aiosqlite

_SOURCES = "CHECK(source IN ('oura', 'garmin'))"

_FITNESS_METRICS = (
    "vo2max",
    "fitness_age",
    "training_status",
    "acute_load",
    "chronic_load",
    "load_balance",
    "endurance_score",
    "hill_score",
    "lactate_threshold_hr",
    "lactate_threshold_pace",
    "cycling_ftp",
)


async def up(db: aiosqlite.Connection) -> None:
    await db.execute(
        f"""CREATE TABLE IF NOT EXISTS wearable_daily (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            source TEXT NOT NULL {_SOURCES},
            sleep_score INTEGER,
            sleep_hours REAL,
            deep_sleep_hours REAL,
            rem_sleep_hours REAL,
            light_sleep_hours REAL,
            awake_hours REAL,
            bedtime TEXT,
            wake_time TEXT,
            sleep_respiration REAL,
            spo2_avg REAL,
            spo2_low REAL,
            resting_hr REAL,
            lowest_hr REAL,
            hrv_avg REAL,
            hrv_status TEXT,
            readiness_score INTEGER,
            body_battery_morning INTEGER,
            body_battery_high INTEGER,
            body_battery_low INTEGER,
            body_battery_charged INTEGER,
            body_battery_drained INTEGER,
            recovery_hours REAL,
            activity_score INTEGER,
            steps INTEGER,
            active_calories REAL,
            total_calories REAL,
            floors REAL,
            intensity_minutes_moderate INTEGER,
            intensity_minutes_vigorous INTEGER,
            stress_high_min REAL,
            stress_medium_min REAL,
            stress_low_min REAL,
            stress_rest_min REAL,
            stress_avg REAL,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(date, source)
        )"""
    )
    metrics = ", ".join(f"'{metric}'" for metric in _FITNESS_METRICS)
    await db.execute(
        f"""CREATE TABLE IF NOT EXISTS wearable_fitness (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            source TEXT NOT NULL {_SOURCES},
            metric TEXT NOT NULL CHECK(metric IN ({metrics})),
            value REAL,
            label TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(date, source, metric)
        )"""
    )
    await db.execute(
        f"""CREATE TABLE IF NOT EXISTS wearable_workouts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL {_SOURCES},
            source_id TEXT NOT NULL,
            date TEXT NOT NULL,
            activity TEXT NOT NULL,
            start_datetime TEXT,
            end_datetime TEXT,
            duration_minutes INTEGER NOT NULL DEFAULT 0,
            distance_meters REAL,
            calories REAL,
            intensity TEXT DEFAULT '',
            avg_hr REAL,
            max_hr REAL,
            aerobic_effect REAL,
            anaerobic_effect REAL,
            training_load REAL,
            perceived_effort INTEGER,
            feel INTEGER,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(source, source_id)
        )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_wearable_workouts_date ON wearable_workouts(date)")
    await db.execute(
        f"""CREATE TABLE IF NOT EXISTS wearable_monthly (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            month TEXT NOT NULL,
            source TEXT NOT NULL {_SOURCES},
            sleep_score REAL,
            readiness_score REAL,
            activity_score REAL,
            steps INTEGER,
            sleep_hours REAL,
            deep_sleep_hours REAL,
            rem_sleep_hours REAL,
            resting_hr REAL,
            lowest_hr REAL,
            hrv_avg REAL,
            cardiovascular_age INTEGER,
            stress_high_min REAL,
            stress_low_min REAL,
            stress_rest_min REAL,
            notes TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(month, source)
        )"""
    )

    legacy = await db.execute_fetchall(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('oura_daily', 'oura_monthly', 'oura_workouts')"
    )
    if len(legacy) < 3:
        return
    await db.execute(
        """INSERT INTO wearable_daily (id, date, source, sleep_score, sleep_hours, deep_sleep_hours,
            rem_sleep_hours, resting_hr, lowest_hr, hrv_avg, readiness_score, activity_score, steps,
            stress_high_min, stress_medium_min, stress_low_min, stress_rest_min, created_at)
        SELECT id, date, 'oura', sleep_score, sleep_duration_hours, deep_sleep_hours,
            rem_sleep_hours, resting_hr, lowest_hr, avg_hrv, readiness_score, activity_score, steps,
            stress_high / 60.0, stress_medium / 60.0, stress_low / 60.0, stress_rest / 60.0, created_at
        FROM oura_daily ORDER BY id"""
    )
    # Why: the sync summed daily seconds into a month that has daily stress; any other month was typed in by hand.
    synced = (
        "month IN (SELECT DISTINCT substr(date, 1, 7) FROM oura_daily WHERE stress_high IS NOT NULL "
        "OR stress_medium IS NOT NULL OR stress_low IS NOT NULL OR stress_rest IS NOT NULL)"
    )
    await db.execute(
        f"""INSERT INTO wearable_monthly (id, month, source, sleep_score, readiness_score, activity_score,
            steps, sleep_hours, deep_sleep_hours, rem_sleep_hours, resting_hr, lowest_hr, hrv_avg,
            cardiovascular_age, stress_high_min, stress_low_min, stress_rest_min, notes, created_at)
        SELECT id, month, 'oura', sleep_score, readiness, activity,
            steps, sleep_duration, deep_sleep, rem_sleep, rhr, lowest_hr, hrv, cardiovascular_age,
            CASE WHEN {synced} THEN stress_stressful / 60.0 ELSE stress_stressful END,
            CASE WHEN {synced} THEN stress_normal / 60.0 ELSE stress_normal END,
            CASE WHEN {synced} THEN stress_restored / 60.0 ELSE stress_restored END,
            notes, created_at
        FROM oura_monthly ORDER BY id"""  # noqa: S608 - fixed SQL text
    )
    await db.execute(
        """INSERT INTO wearable_workouts (id, source, source_id, date, activity, start_datetime, end_datetime,
            duration_minutes, distance_meters, calories, intensity, created_at)
        SELECT id, 'oura', oura_id, date, activity, start_datetime, end_datetime,
            duration_minutes, distance_meters, calories, intensity, created_at
        FROM oura_workouts ORDER BY id"""
    )
    for table in ("oura_daily", "oura_monthly", "oura_workouts"):
        await db.execute(f"DROP TABLE IF EXISTS {table}")
