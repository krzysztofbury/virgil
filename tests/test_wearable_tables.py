"""Oura data moves into the source-neutral wearable tables (migration 041) and reads the same.

Every database here starts at migration 040 with synthetic Oura rows, the shape
an account had before the move, and is then migrated to head. The answers the
pages, the API, the briefing, the summaries and the exports give are the ones
the pre-041 code gave for the same rows.
"""

import asyncio
import importlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import aiosqlite
import pytest

from tests.helpers import user_db_path

TODAY = date.today()
MONTH = TODAY.isoformat()[:7]
CREATED = "2026-01-02 03:04:05"


MARKDOWN_OURA = f"""## Oura Ring Data

### Sleep Score
* 2025-01: 78.5
* {MONTH}: 76

### Readiness
* 2025-01: 74
* {MONTH}: 75.5

### Activity
* 2025-01: 80
* {MONTH}: 66

### Steps
* 2025-01: 9100
* {MONTH}: 8400

### Sleep Duration
* 2025-01: 7.2 h
* {MONTH}: 7.1 h

### Deep Sleep
* 2025-01: 1.3 h
* {MONTH}: 1.25 h

### REM Sleep
* 2025-01: 1.6 h
* {MONTH}: 1.55 h

### Resting HR
* 2025-01: 54 bpm
* {MONTH}: 54.3 bpm

### Lowest HR
* 2025-01: 49 bpm
* {MONTH}: 49.5 bpm

### HRV
* 2025-01: 41 ms
* {MONTH}: 44.2 ms

### Cardio Age
* 2025-01: 33

### Stress
* 2025-01: 10 normal, 5 stressful, 3 restored
* {MONTH}: 80 normal, 150 stressful, 570 restored

"""


def _day(days_ago: int) -> str:
    return (TODAY - timedelta(days=days_ago)).isoformat()


TODAY_ROW = {
    "id": 9,
    "date": _day(0),
    "sleep_score": 81,
    "readiness_score": 77,
    "activity_score": None,
    "steps": None,
    "sleep_duration_hours": 7.42,
    "deep_sleep_hours": 1.31,
    "rem_sleep_hours": 1.62,
    "resting_hr": 52.4,
    "lowest_hr": 48.0,
    "avg_hrv": 45.6,
    "stress_high": 1830,
    "stress_medium": 600,
    "stress_low": 900,
    "stress_rest": 5430,
    "created_at": CREATED,
}


async def _pre_041(path: Path, *, upgrade: bool = True) -> None:
    """An account database at migration 040 holding Oura data, migrated to head when `upgrade`."""
    from app.migrations.runner import run_migrations

    db = await aiosqlite.connect(path)
    db.row_factory = aiosqlite.Row
    try:
        await db.execute("PRAGMA foreign_keys=ON")
        await run_migrations(db, up_to=40)
        await db.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES('onboarding_completed', '1')")
        await db.execute(
            f"INSERT INTO oura_daily ({', '.join(TODAY_ROW)}) VALUES ({', '.join('?' * len(TODAY_ROW))})",  # noqa: S608
            tuple(TODAY_ROW.values()),
        )
        await db.executemany(
            "INSERT INTO oura_daily (id, date, sleep_score, readiness_score, activity_score, steps, "
            "sleep_duration_hours, deep_sleep_hours, rem_sleep_hours, resting_hr, lowest_hr, avg_hrv, "
            "stress_high, stress_medium, stress_low, stress_rest, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 7.0, 1.2, 1.5, 55, 50, ?, 1200, 300, 600, 3600, ?)",
            [(9 - i, _day(i), 70 + i, 70 + i, 60 + i, 8000 + 100 * i, 40 + i, CREATED) for i in range(1, 9)],
        )
        await db.executemany(
            "INSERT INTO oura_monthly (id, month, sleep_score, readiness, activity, steps, sleep_duration, "
            "deep_sleep, rem_sleep, rhr, lowest_hr, hrv, cardiovascular_age, stress_normal, stress_stressful, "
            "stress_restored, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    1,
                    "2025-01",
                    78.5,
                    74.0,
                    80.0,
                    9100,
                    7.2,
                    1.3,
                    1.6,
                    54.0,
                    49.0,
                    41.0,
                    33,
                    10,
                    5,
                    3,
                    "synthetic",
                    CREATED,
                ),
                (
                    2,
                    MONTH,
                    76.0,
                    75.5,
                    66.0,
                    8400,
                    7.1,
                    1.25,
                    1.55,
                    54.3,
                    49.5,
                    44.2,
                    None,
                    4800,
                    9000,
                    34200,
                    "",
                    CREATED,
                ),
            ],
        )
        await db.executemany(
            "INSERT INTO oura_workouts (id, date, activity, duration_minutes, calories, distance_meters, intensity, "
            "start_datetime, end_datetime, oura_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    1,
                    _day(1),
                    "running",
                    42,
                    410.0,
                    7200.0,
                    "moderate",
                    f"{_day(1)}T07:00:00",
                    f"{_day(1)}T07:42:00",
                    "oura-w-1",
                    CREATED,
                ),
                (
                    2,
                    _day(0),
                    "cycling",
                    30,
                    250.0,
                    None,
                    "easy",
                    f"{_day(0)}T18:00:00",
                    f"{_day(0)}T18:30:00",
                    "oura-w-2",
                    CREATED,
                ),
            ],
        )
        await db.execute(
            "INSERT INTO experiments (id, title, description, start_date, num_weeks) VALUES (1, 'Run more', '', ?, 4)",
            (_day(3),),
        )
        await db.execute(
            "INSERT INTO experiment_activity_types (id, experiment_id, name, source_match, kind) "
            "VALUES (1, 1, 'Run', 'running', 'duration')"
        )
        await db.execute(
            "INSERT INTO experiment_entries (experiment_id, date, activity_type_id, value, notes, source, source_ref) "
            "VALUES (1, ?, 1, 42, 'Oura: running (moderate)', 'oura', 'oura-w-1')",
            (_day(1),),
        )
        await db.commit()
        if upgrade:
            await run_migrations(db)
    finally:
        await db.close()


@pytest.fixture
def migrated(tmp_path) -> Path:
    path = tmp_path / "account.db"
    asyncio.run(_pre_041(path))
    return path


@pytest.fixture
def oura_account(auth_client, migrated):
    """The signed-in test account, its database replaced by the migrated pre-041 one."""
    with closing(sqlite3.connect(migrated)) as source, closing(sqlite3.connect(user_db_path())) as target:
        source.backup(target)
    return auth_client


async def _open(path: Path) -> aiosqlite.Connection:
    db = await aiosqlite.connect(path)
    db.row_factory = aiosqlite.Row
    return db


def _rows(path: Path, sql: str) -> list[dict]:
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(sql)]


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def test_migration_moves_every_oura_row_into_source_oura_and_drops_the_old_tables(migrated):
    tables = {row["name"] for row in _rows(migrated, "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert not tables & {"oura_daily", "oura_monthly", "oura_workouts"}
    assert {"wearable_daily", "wearable_fitness", "wearable_workouts", "wearable_monthly"} <= tables

    daily = {row["date"]: row for row in _rows(migrated, "SELECT * FROM wearable_daily")}
    assert len(daily) == 9
    assert {row["source"] for row in daily.values()} == {"oura"}
    today = daily[_day(0)]
    assert (today["id"], today["sleep_hours"], today["hrv_avg"], today["created_at"]) == (9, 7.42, 45.6, CREATED)
    # Why: Oura counts stress in seconds; the neutral columns hold minutes.
    assert (
        today["stress_high_min"],
        today["stress_medium_min"],
        today["stress_low_min"],
        today["stress_rest_min"],
    ) == (
        30.5,
        10.0,
        15.0,
        90.5,
    )

    monthly = {row["month"]: row for row in _rows(migrated, "SELECT * FROM wearable_monthly")}
    assert {row["source"] for row in monthly.values()} == {"oura"}
    assert monthly["2025-01"]["readiness_score"] == 74.0
    assert monthly["2025-01"]["resting_hr"] == 54.0
    assert monthly["2025-01"]["notes"] == "synthetic"
    # Why: a month with no synced daily stress was typed in by hand, in units the migration cannot know.
    assert (monthly["2025-01"]["stress_low_min"], monthly["2025-01"]["stress_high_min"]) == (10, 5)
    assert (monthly[MONTH]["stress_low_min"], monthly[MONTH]["stress_high_min"], monthly[MONTH]["stress_rest_min"]) == (
        80.0,
        150.0,
        570.0,
    )

    workouts = {row["source_id"]: row for row in _rows(migrated, "SELECT * FROM wearable_workouts")}
    assert set(workouts) == {"oura-w-1", "oura-w-2"}
    assert {row["source"] for row in workouts.values()} == {"oura"}
    assert workouts["oura-w-1"]["duration_minutes"] == 42
    assert workouts["oura-w-2"]["distance_meters"] is None


def test_running_migration_041_again_changes_nothing(migrated):
    migration = importlib.import_module("app.migrations.041_wearable_tables")
    before = _rows(migrated, "SELECT * FROM wearable_daily ORDER BY id")

    async def again():
        db = await _open(migrated)
        try:
            await migration.up(db)
            await db.commit()
        finally:
            await db.close()

    asyncio.run(again())
    assert _rows(migrated, "SELECT * FROM wearable_daily ORDER BY id") == before


def test_dashboard_shows_the_pre_041_oura_card(oura_account):
    page = _text(oura_account.get("/").text)
    for fragment in (
        "81 Sleep +7 vs 7-day avg",
        "77 Readiness +3 vs 7-day avg",
        "46 HRV +2 vs 7-day avg",
        "52 RHR -3 vs 7-day avg",
        "61 Activity (yesterday)",
        "8,100 Steps (yesterday)",
        "Stress: 30min Recovery: 90min",
    ):
        assert fragment in page


def test_oura_page_shows_the_pre_041_days_months_and_baseline(oura_account):
    page = _text(oura_account.get("/oura").text)
    for fragment in (
        "Readiness 77 7-day baseline 74 +3 versus baseline &middot; above",
        "Sleep 81 Score 7.4 h Total 1.3 h Deep 1.6 h REM Activity 61 Score (yesterday) 8,100 Steps (yesterday)",
        "Recovery 77 Readiness 46 HRV (ms) 52 RHR (bpm) Stress: 30min Recovery: 90min",
    ):
        assert fragment in page
    readiness = oura_account.get("/oura/readiness").text
    assert "[74.0, 75.5]" in readiness


def test_api_oura_today_returns_the_pre_041_row(oura_account):
    headers = {"Authorization": "Bearer test-key-123"}
    assert oura_account.get("/api/oura/today", headers=headers).json() == TODAY_ROW
    assert oura_account.get("/api/summary", headers=headers).json()["oura_latest"] == TODAY_ROW


def test_briefing_summary_and_markdown_export_read_the_pre_041_values(migrated, monkeypatch):
    from app.services import experiment_summary
    from app.services.briefing import _gather_context
    from app.services.markdown_export import export_markdown

    prompts = []

    async def capture(_db, _system, user):
        prompts.append(user)
        return ""

    monkeypatch.setattr(experiment_summary, "call_llm", capture)

    async def scenario():
        db = await _open(migrated)
        try:
            context = await _gather_context(db, TODAY)
            for week in (1, 2):
                await experiment_summary.build_week_summary(db, 1, week)
            markdown = await export_markdown(db, "all", None)
            return context, markdown
        finally:
            await db.close()

    context, markdown = asyncio.run(scenario())
    assert "Today's Oura: sleep=81, readiness=77, HRV=46, RHR=52" in context
    assert f"  {_day(0)} | Sleep:81 Readiness:77 HRV:45.6 RHR:52.4 Steps:None Deep:1.31h" in "".join(prompts)
    section = markdown[markdown.index("## Oura Ring Data") : markdown.index("## Experiments")]
    assert section == MARKDOWN_OURA


def test_a_pre_041_export_imports_into_source_oura_rows(tmp_path):
    from app.services.data_transfer import _stage, export_document

    old = tmp_path / "old.db"
    asyncio.run(_pre_041(old, upgrade=False))

    async def scenario():
        db = await _open(old)
        try:
            document = await export_document(db)
        finally:
            await db.close()
        assert document["schema_version"] == 40
        assert {"oura_daily", "oura_monthly", "oura_workouts"} <= set(document["tables"])
        bundle = tmp_path / "bundle.json"
        bundle.write_text(json.dumps(document))
        return await _stage(bundle, tmp_path / "staged.db")

    report = asyncio.run(scenario())
    assert report["counts"]["wearable_daily"] == 9
    assert report["counts"]["wearable_monthly"] == 2
    assert report["counts"]["wearable_workouts"] == 2
    staged = tmp_path / "staged.db"
    assert {row["source"] for row in _rows(staged, "SELECT source FROM wearable_daily")} == {"oura"}
    assert {row["source_id"] for row in _rows(staged, "SELECT source_id FROM wearable_workouts")} == {
        "oura-w-1",
        "oura-w-2",
    }


def test_an_oura_sync_after_the_migration_adds_no_duplicate_experiment_entries(migrated, monkeypatch):
    from app.services import oura_api

    async def token(_db):
        return "token"

    async def daily(_token, _start, _end):
        return {}, {"daily_sleep"}

    async def workouts(_token, _start, _end):
        return [
            {
                "oura_id": "oura-w-1",
                "date": _day(1),
                "activity": "running",
                "duration_minutes": 42,
                "calories": 410.0,
                "distance_meters": 7200.0,
                "intensity": "moderate",
                "start_datetime": f"{_day(1)}T07:00:00",
                "end_datetime": f"{_day(1)}T07:42:00",
            },
            {
                "oura_id": "oura-w-3",
                "date": _day(0),
                "activity": "Running",
                "duration_minutes": 25,
                "calories": None,
                "distance_meters": None,
                "intensity": "",
                "start_datetime": "",
                "end_datetime": "",
            },
        ]

    monkeypatch.setattr(oura_api, "ensure_valid_token", token)
    monkeypatch.setattr(oura_api, "fetch_oura_daily", daily)
    monkeypatch.setattr(oura_api, "fetch_oura_workouts", workouts)

    async def scenario():
        db = await _open(migrated)
        try:
            for _ in range(2):
                await oura_api.sync_oura_from_api(db, days_back=3)
        finally:
            await db.close()

    asyncio.run(scenario())
    entries = _rows(migrated, "SELECT source, source_ref, value FROM experiment_entries ORDER BY source_ref")
    assert entries == [
        {"source": "oura", "source_ref": "oura-w-1", "value": 42},
        {"source": "oura", "source_ref": "oura-w-3", "value": 25},
    ]
    assert len(_rows(migrated, "SELECT id FROM wearable_workouts")) == 3
