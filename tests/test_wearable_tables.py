"""Oura data moves into the source-neutral wearable tables (migration 041) and reads the same.

Every database here starts at migration 040 with synthetic Oura rows, the shape
an account had before the move, and is then migrated to head. Most then get
`garmin` rows with other values beside them, which no reader shows while an
Oura row exists for the same date and no primary source is chosen. The answers
the pages, the API, the briefing and the summaries give are the ones the
pre-041 code gave for the same rows. The
Markdown export's monthly stress line is the one exception: it prints whole
minutes, labelled `min`, where the pre-041 export printed Oura's seconds.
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

from tests.helpers import csrf_token, user_db_path

TODAY = date.today()
MONTH = TODAY.isoformat()[:7]
NEXT_MONTH = (TODAY.replace(day=1) + timedelta(days=32)).isoformat()[:7]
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
* 2025-01: 10 min normal, 5 min stressful, 3 min restored
* {MONTH}: 17 min normal, 80 min stressful, 570 min restored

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
                    1000,
                    4810,
                    34201,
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
            # Why: weeks start on Monday, so a start a week ago puts week 1 in last week and week 2 in this one.
            (_day(7),),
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


def _add_garmin(path: Path) -> None:
    """Garmin rows on every Oura date and one newer, a month beside each Oura month and one newer, a run."""
    with closing(sqlite3.connect(path)) as conn:
        conn.executemany(
            "INSERT INTO wearable_daily (date, source, sleep_score, readiness_score, activity_score, steps, "
            "sleep_hours, deep_sleep_hours, rem_sleep_hours, resting_hr, lowest_hr, hrv_avg, stress_high_min, "
            "stress_medium_min, stress_low_min, stress_rest_min) "
            "VALUES (?, 'garmin', 11, 12, 13, 14, 2.0, 0.2, 0.3, 99, 98, 9, 1, 2, 3, 4)",
            [(_day(i),) for i in range(-1, 9)],
        )
        conn.executemany(
            "INSERT INTO wearable_monthly (month, source, sleep_score, readiness_score, activity_score, steps, "
            "sleep_hours, deep_sleep_hours, rem_sleep_hours, resting_hr, lowest_hr, hrv_avg, cardiovascular_age, "
            "stress_high_min, stress_low_min, stress_rest_min, notes) "
            "VALUES (?, 'garmin', 11, 12, 13, 14, 2.0, 0.2, 0.3, 99, 98, 9, 70, 1, 3, 4, 'garmin')",
            [("2025-01",), (MONTH,), (NEXT_MONTH,)],
        )
        conn.execute(
            "INSERT INTO wearable_workouts (source, source_id, date, activity, duration_minutes) "
            "VALUES ('garmin', 'garmin-w-1', ?, 'running', 55)",
            (_day(0),),
        )
        conn.commit()


@pytest.fixture
def mixed(migrated) -> Path:
    _add_garmin(migrated)
    return migrated


def _replace_account_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(user_db_path())) as target:
        source.backup(target)


@pytest.fixture
def oura_account(auth_client, mixed):
    """The signed-in test account, its database replaced by the migrated pre-041 one with Garmin rows added."""
    _replace_account_db(mixed)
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

    assert _rows(migrated, "SELECT * FROM wearable_monthly ORDER BY id") == [
        {
            "id": 1,
            "month": "2025-01",
            "source": "oura",
            "sleep_score": 78.5,
            "readiness_score": 74.0,
            "activity_score": 80.0,
            "steps": 9100,
            "sleep_hours": 7.2,
            "deep_sleep_hours": 1.3,
            "rem_sleep_hours": 1.6,
            "resting_hr": 54.0,
            "lowest_hr": 49.0,
            "hrv_avg": 41.0,
            "cardiovascular_age": 33,
            # Why: a month with no synced daily stress was typed in by hand, in units the migration cannot know.
            "stress_low_min": 10,
            "stress_high_min": 5,
            "stress_rest_min": 3,
            "notes": "synthetic",
            "created_at": CREATED,
        },
        {
            "id": 2,
            "month": MONTH,
            "source": "oura",
            "sleep_score": 76.0,
            "readiness_score": 75.5,
            "activity_score": 66.0,
            "steps": 8400,
            "sleep_hours": 7.1,
            "deep_sleep_hours": 1.25,
            "rem_sleep_hours": 1.55,
            "resting_hr": 54.3,
            "lowest_hr": 49.5,
            "hrv_avg": 44.2,
            "cardiovascular_age": None,
            "stress_low_min": 1000 / 60,
            "stress_high_min": 4810 / 60,
            "stress_rest_min": 34201 / 60,
            "notes": "",
            "created_at": CREATED,
        },
    ]

    assert _rows(migrated, "SELECT * FROM wearable_workouts ORDER BY id") == [
        {
            "id": 1,
            "source": "oura",
            "source_id": "oura-w-1",
            "date": _day(1),
            "activity": "running",
            "start_datetime": f"{_day(1)}T07:00:00",
            "end_datetime": f"{_day(1)}T07:42:00",
            "duration_minutes": 42,
            "distance_meters": 7200.0,
            "calories": 410.0,
            "intensity": "moderate",
            "avg_hr": None,
            "max_hr": None,
            "aerobic_effect": None,
            "anaerobic_effect": None,
            "training_load": None,
            "perceived_effort": None,
            "feel": None,
            "created_at": CREATED,
        },
        {
            "id": 2,
            "source": "oura",
            "source_id": "oura-w-2",
            "date": _day(0),
            "activity": "cycling",
            "start_datetime": f"{_day(0)}T18:00:00",
            "end_datetime": f"{_day(0)}T18:30:00",
            "duration_minutes": 30,
            "distance_meters": None,
            "calories": 250.0,
            "intensity": "easy",
            "avg_hr": None,
            "max_hr": None,
            "aerobic_effect": None,
            "anaerobic_effect": None,
            "training_load": None,
            "perceived_effort": None,
            "feel": None,
            "created_at": CREATED,
        },
    ]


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


def test_dashboard_without_a_wearable_day_today_shows_the_latest_oura_month(oura_account):
    with closing(sqlite3.connect(user_db_path())) as conn:
        conn.execute("DELETE FROM wearable_daily WHERE date = ?", (_day(0),))
        conn.commit()
    assert f"76 Sleep 75 Readiness 44 HRV 8400 Steps {MONTH}" in _text(oura_account.get("/").text)


def test_oura_page_shows_the_pre_041_days_months_and_baseline(oura_account):
    html = oura_account.get("/wearables?source=oura").text
    page = _text(html)
    for fragment in (
        "Readiness 77 7-day baseline 74 +3 versus baseline &middot; above",
        "Sleep 81 Score 7.4 h Total 1.3 h Deep 1.6 h REM Activity 61 Score (yesterday) 8,100 Steps (yesterday)",
        "Recovery 77 Readiness 46 HRV (ms) 52 RHR (bpm) Stress: 30min Recovery: 90min",
        "Daily Trends",
        f"{_day(0)} 81 77 - 46 52 7.4 h -",
        f"{_day(1)} 71 71 61 41 55 7.0 h 8,100",
        f"{MONTH} 76 75 66 8,400 7.1 h 44 54",
        "2025-01 78 74 80 9,100 7.2 h 41 54",
    ):
        assert fragment in page
    older = range(8, 0, -1)
    for trend in (
        [40.0 + i for i in older] + [45.6],
        [70 + i for i in older] + [81],
        [70 + i for i in older] + [77],
        [55.0 for _ in older] + [52.4],
    ):
        assert f"data: {json.dumps(trend)}," in html


@pytest.mark.parametrize(
    ("metric", "values"),
    [
        ("sleep_score", [78.5, 76.0]),
        ("readiness", [74.0, 75.5]),
        ("activity", [80.0, 66.0]),
        ("sleep_duration", [7.2, 7.1]),
        ("deep_sleep", [1.3, 1.25]),
        ("rem_sleep", [1.6, 1.55]),
        ("rhr", [54.0, 54.3]),
        ("hrv", [41.0, 44.2]),
    ],
)
def test_each_oura_metric_page_charts_the_oura_months(oura_account, metric, values):
    assert json.dumps(values) in oura_account.get(f"/wearables/{metric}?source=oura").text


def test_oura_page_without_oura_days_shows_no_daily_trends(auth_client):
    with closing(sqlite3.connect(user_db_path())) as conn:
        conn.execute("INSERT INTO wearable_daily (date, source, readiness_score) VALUES ('2020-01-01', 'garmin', 50)")
        conn.commit()
    assert "Daily Trends" not in auth_client.get("/wearables?source=oura").text


def test_the_monthly_form_names_minutes_as_the_stress_unit(auth_client):
    page = _text(auth_client.get("/wearables").text)
    assert "Stress Normal (min) Stress Stressful (min) Stress Restored (min)" in page


def _post(client, path: str, data: dict):
    token = csrf_token(client, "/wearables")
    return client.post(path, data={**data, "_csrf_token": token}, follow_redirects=False)


def test_the_monthly_form_stores_each_field_in_its_oura_column(oura_account):
    form = {
        "month": "2024-03",
        "sleep_score": "81.5",
        "readiness": "72.5",
        "activity": "63.5",
        "steps": "9321",
        "sleep_duration": "7.25",
        "deep_sleep": "1.15",
        "rem_sleep": "1.45",
        "rhr": "53.5",
        "lowest_hr": "47.5",
        "hrv": "42.5",
        "cardiovascular_age": "31",
        "stress_normal": "101",
        "stress_stressful": "202",
        "stress_restored": "303",
        "notes": "typed",
    }
    assert _post(oura_account, "/wearables/save", form).status_code == 303
    row = _rows(user_db_path(), "SELECT * FROM wearable_monthly WHERE month = '2024-03'")
    assert [{key: value for key, value in r.items() if key not in ("id", "created_at")} for r in row] == [
        {
            "month": "2024-03",
            "source": "oura",
            "sleep_score": 81.5,
            "readiness_score": 72.5,
            "activity_score": 63.5,
            "steps": 9321,
            "sleep_hours": 7.25,
            "deep_sleep_hours": 1.15,
            "rem_sleep_hours": 1.45,
            "resting_hr": 53.5,
            "lowest_hr": 47.5,
            "hrv_avg": 42.5,
            "cardiovascular_age": 31,
            "stress_low_min": 101,
            "stress_high_min": 202,
            "stress_rest_min": 303,
            "notes": "typed",
        }
    ]


def test_saving_an_existing_month_corrects_the_oura_row_only(oura_account):
    garmin_before = _rows(user_db_path(), "SELECT * FROM wearable_monthly WHERE source = 'garmin' ORDER BY month")
    form = {
        "month": "2025-01",
        "sleep_score": "61.5",
        "readiness": "62.5",
        "activity": "63.5",
        "steps": "6400",
        "sleep_duration": "6.5",
        "deep_sleep": "0.6",
        "rem_sleep": "0.7",
        "rhr": "68.5",
        "lowest_hr": "69.5",
        "hrv": "70.5",
        "cardiovascular_age": "71",
        "stress_normal": "72",
        "stress_stressful": "73",
        "stress_restored": "74",
        "notes": "corrected",
    }
    assert _post(oura_account, "/wearables/save", form).status_code == 303
    assert _rows(user_db_path(), "SELECT * FROM wearable_monthly WHERE source = 'oura' AND month = '2025-01'") == [
        {
            "id": 1,
            "month": "2025-01",
            "source": "oura",
            "sleep_score": 61.5,
            "readiness_score": 62.5,
            "activity_score": 63.5,
            "steps": 6400,
            "sleep_hours": 6.5,
            "deep_sleep_hours": 0.6,
            "rem_sleep_hours": 0.7,
            "resting_hr": 68.5,
            "lowest_hr": 69.5,
            "hrv_avg": 70.5,
            "cardiovascular_age": 71,
            "stress_low_min": 72,
            "stress_high_min": 73,
            "stress_rest_min": 74,
            "notes": "corrected",
            "created_at": CREATED,
        }
    ]
    assert (
        _rows(user_db_path(), "SELECT * FROM wearable_monthly WHERE source = 'garmin' ORDER BY month") == garmin_before
    )


def test_deleting_an_oura_month_keeps_the_garmin_month(oura_account):
    response = _post(oura_account, "/wearables/delete", {"month": "2025-01", "source": "oura"})
    assert response.status_code == 303
    assert "error" not in response.headers["location"]
    assert _rows(user_db_path(), "SELECT source FROM wearable_monthly WHERE month = '2025-01'") == [
        {"source": "garmin"}
    ]


def test_api_oura_today_returns_the_pre_041_row(oura_account):
    headers = {"Authorization": "Bearer test-key-123"}
    expected = json.dumps(TODAY_ROW, sort_keys=True)
    assert json.dumps(oura_account.get("/api/oura/today", headers=headers).json(), sort_keys=True) == expected
    summary = oura_account.get("/api/summary", headers=headers).json()
    assert json.dumps(summary["oura_latest"], sort_keys=True) == expected


def test_briefing_summary_and_markdown_export_read_the_pre_041_values(mixed, monkeypatch):
    from app.services import experiment_summary
    from app.services.briefing import _gather_context
    from app.services.markdown_export import export_markdown

    prompts = []

    async def capture(_db, _system, user):
        prompts.append(user)
        return ""

    monkeypatch.setattr(experiment_summary, "call_llm", capture)

    async def scenario():
        db = await _open(mixed)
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
    for prompt in prompts:
        oura_dates = [line.split(" | ")[0] for line in prompt.splitlines() if re.match(r"  \S+ \| Sleep:", line)]
        assert oura_dates == sorted(set(oura_dates))
        assert oura_dates
    section = markdown[markdown.index("## Oura Ring Data") : markdown.index("## Experiments")]
    assert section == MARKDOWN_OURA


def test_markdown_export_prints_a_stress_value_that_is_not_a_finite_number_as_it_is(migrated):
    from app.services.markdown_export import export_markdown

    with closing(sqlite3.connect(migrated)) as conn:
        conn.execute(
            "INSERT INTO wearable_monthly (month, source, sleep_score, stress_low_min, stress_high_min, "
            "stress_rest_min) VALUES ('2024-06', 'oura', 70, 'about 5', 1e999, NULL)"
        )
        conn.commit()

    async def scenario():
        db = await _open(migrated)
        try:
            return await export_markdown(db, "all", None)
        finally:
            await db.close()

    assert "* 2024-06: about 5 min normal, inf min stressful,  restored" in asyncio.run(scenario())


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


def test_an_oura_sync_after_the_migration_adds_no_duplicate_experiment_entries(mixed, monkeypatch):
    from app.services import oura_api

    async def token(_db):
        return "token"

    async def daily(_token, _start, _end):
        return {_day(0): {"sleep_score": 81}}, {"daily_sleep"}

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
        db = await _open(mixed)
        try:
            for _ in range(2):
                await oura_api.sync_oura_from_api(db, days_back=3)
        finally:
            await db.close()

    asyncio.run(scenario())
    entries = _rows(mixed, "SELECT source, source_ref, value FROM experiment_entries ORDER BY source_ref")
    assert entries == [
        {"source": "oura", "source_ref": "oura-w-1", "value": 42},
        {"source": "oura", "source_ref": "oura-w-3", "value": 25},
    ]
    assert len(_rows(mixed, "SELECT id FROM wearable_workouts WHERE source = 'oura'")) == 3
    month_scores = [81] + [70 + i for i in range(1, 9) if _day(i)[:7] == MONTH]
    assert _rows(mixed, f"SELECT sleep_score FROM wearable_monthly WHERE source = 'oura' AND month = '{MONTH}'") == [  # noqa: S608
        {"sleep_score": round(sum(month_scores) / len(month_scores), 1)}
    ]
