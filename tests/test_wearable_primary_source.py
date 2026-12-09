"""The primary wearable source decides which device's row a one-value-per-day reader shows (ADR 0047).

Every account here holds synthetic Oura and Garmin days on the same dates, on
deliberately different scales: Oura's past week scores 80 for sleep and
readiness, Garmin's 50. A reader that mixes the two devices in one card, or
compares one device's day with the other's past, shows numbers neither device
could produce.
"""

import asyncio
import json
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import aiosqlite
import pytest

from tests.helpers import csrf_token, user_db_path

TODAY = date.today()


def _day(days_ago: int) -> str:
    return (TODAY - timedelta(days=days_ago)).isoformat()


def _text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def _sql(statement: str, params=()) -> list[dict]:
    with closing(sqlite3.connect(user_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(row) for row in conn.execute(statement, params)]
        conn.commit()
        return rows


def _day_row(day: str, source: str, sleep, readiness, hrv, rhr, steps=None) -> None:
    _sql(
        "INSERT INTO wearable_daily (date, source, sleep_score, readiness_score, hrv_avg, resting_hr, steps) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (day, source, sleep, readiness, hrv, rhr, steps),
    )


def _set_primary(source: str) -> None:
    _sql("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', ?)", (source,))


@pytest.fixture
def two_devices(auth_client):
    """A week of both devices behind today, with nothing for today yet."""
    for i in range(1, 8):
        _day_row(_day(i), "oura", 80, 80, 40, 50, 8000)
        _day_row(_day(i), "garmin", 50, 50, 70, 60, 5000)
    return auth_client


def _insights(client) -> str:
    page = _text(client.get("/").text)
    return page[page.index("Insights") : page.index("Measurements")]


def test_a_day_only_the_other_device_has_shows_its_whole_row_named_and_against_its_own_past(two_devices):
    _set_primary("oura")
    _day_row(_day(0), "garmin", 60, 55, 72, 58)

    card = _insights(two_devices)

    assert card.startswith("Insights Garmin From Garmin: Oura has no data for this.")
    for fragment in (
        "60 Sleep +10 vs 7-day avg",
        "55 Readiness +5 vs 7-day avg",
        "72 HRV +2 vs 7-day avg",
        "58 RHR -2 vs 7-day avg",
    ):
        assert fragment in card
    assert "5,000 Steps (yesterday)" in card


def test_the_primary_row_is_shown_whole_even_where_the_other_device_has_a_value_it_lacks(two_devices):
    _set_primary("oura")
    _day_row(_day(0), "oura", 85, None, 42, 49)
    _day_row(_day(0), "garmin", 60, 55, 72, 58, 6000)

    card = _insights(two_devices)

    assert card.startswith("Insights Oura 85 Sleep +5 vs 7-day avg - Readiness 42 HRV +2 vs 7-day avg")
    assert "49 RHR -1 vs 7-day avg" in card
    assert "8,000 Steps (yesterday)" in card
    assert "From " not in card
    assert "55" not in card and "6,000" not in card


def test_choosing_garmin_shows_its_row_without_a_note_and_falls_back_to_the_oura_month(two_devices):
    _day_row(_day(0), "oura", 85, 81, 42, 49)
    _day_row(_day(0), "garmin", 60, 55, 72, 58)
    token = csrf_token(two_devices, "/settings?tab=integrations")

    response = two_devices.post(
        "/settings/wearables/primary",
        data={"primary_source": "garmin", "_csrf_token": token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    card = _insights(two_devices)
    assert card.startswith("Insights Garmin 60 Sleep +10 vs 7-day avg 55 Readiness +5 vs 7-day avg")
    assert "From " not in card

    _sql("DELETE FROM wearable_daily WHERE date = ?", (_day(0),))
    _sql("INSERT INTO wearable_monthly (month, source, sleep_score) VALUES ('2026-01', 'oura', 77)")
    assert _insights(two_devices).startswith("Insights Oura From Oura: Garmin has no data for this. 77 Sleep")


def test_an_unknown_device_is_refused_and_keeps_the_choice(two_devices):
    _set_primary("oura")
    token = csrf_token(two_devices, "/settings?tab=integrations")

    response = two_devices.post("/settings/wearables/primary", data={"primary_source": "fitbit", "_csrf_token": token})

    assert "Choose one of the listed devices." in response.text
    assert _sql("SELECT value FROM app_settings WHERE key = 'wearable_primary_source'") == [{"value": "oura"}]


def test_with_one_device_neither_the_dashboard_nor_settings_change(auth_client):
    for i in range(0, 8):
        _day_row(_day(i), "oura", 80, 80, 40, 50, 8000)

    card = _insights(auth_client)
    assert card.startswith("Insights Oura 80 Sleep")
    assert "From " not in card
    assert "Main device" not in auth_client.get("/settings?tab=integrations").text

    _day_row(_day(0), "garmin", 60, 55, 72, 58)
    settings = _text(auth_client.get("/settings?tab=integrations").text)
    assert "Main device" in settings
    assert re.search(r'aria-pressed="true">Oura<', auth_client.get("/settings?tab=integrations").text)
    assert _insights(auth_client).startswith("Insights Oura 80 Sleep")


def _with_db(scenario):
    async def run():
        db = await aiosqlite.connect(user_db_path())
        db.row_factory = aiosqlite.Row
        try:
            return await scenario(db)
        finally:
            await db.close()

    return asyncio.run(run())


def test_the_briefing_names_the_device_its_row_came_from(two_devices):
    from app.services.briefing import _gather_context

    _set_primary("garmin")
    _day_row(_day(0), "oura", 85, 81, 42, 49)
    assert "Today's Oura: sleep=85, readiness=81, HRV=42, RHR=49" in _with_db(lambda db: _gather_context(db, TODAY))

    _day_row(_day(0), "garmin", 60, 55, 72, 58)
    context = _with_db(lambda db: _gather_context(db, TODAY))
    assert "Today's Garmin: sleep=60, readiness=55, HRV=72, RHR=58" in context
    assert "Oura" not in context


def test_the_experiment_summary_shows_one_row_per_day_and_tags_the_other_device(two_devices, monkeypatch):
    from app.services import experiment_summary

    _set_primary("oura")
    _sql("DELETE FROM wearable_daily WHERE source = 'oura' AND date = ?", (_day(3),))
    _sql(
        "INSERT INTO experiments (id, title, description, start_date, num_weeks) VALUES (1, 'Run more', '', ?, 4)",
        (_day(7),),
    )
    prompts = []

    async def capture(_db, _system, user):
        prompts.append(user)
        return ""

    monkeypatch.setattr(experiment_summary, "call_llm", capture)

    async def both_weeks(db):
        for week in (1, 2):
            await experiment_summary.build_week_summary(db, 1, week)

    _with_db(both_weeks)
    lines = [line for line in "\n".join(prompts).splitlines() if re.match(r"  \S+ \| Sleep:", line)]
    assert sorted(line.split(" | ")[0].strip() for line in lines) == [_day(i) for i in range(7, 0, -1)]
    assert f"  {_day(3)} | Sleep:50 Readiness:50 HRV:70.0 RHR:60.0 Steps:5000 Deep:Noneh (Garmin)" in lines
    assert f"  {_day(2)} | Sleep:80 Readiness:80 HRV:40.0 RHR:50.0 Steps:8000 Deep:Noneh" in lines


def _workout(source: str, source_id: str, day: str, minutes: int) -> None:
    _sql(
        "INSERT INTO wearable_workouts (source, source_id, date, activity, duration_minutes) "
        "VALUES (?, ?, ?, 'running', ?)",
        (source, source_id, day, minutes),
    )


def _entries() -> list[dict]:
    return _sql("SELECT date, value, notes, source, source_ref FROM experiment_entries ORDER BY date, source")


def test_only_primary_workouts_feed_experiments_and_a_switch_rewrites_and_doubles_nothing(two_devices):
    _set_primary("oura")
    _sql(
        "INSERT INTO experiments (id, title, description, start_date, num_weeks) VALUES (1, 'Run more', '', ?, 4)",
        (_day(7),),
    )
    _sql(
        "INSERT INTO experiment_activity_types (id, experiment_id, name, source_match, kind) "
        "VALUES (1, 1, 'Run', 'running', 'duration')"
    )
    _workout("oura", "oura-2", _day(2), 40)
    _workout("garmin", "garmin-2", _day(2), 45)
    _workout("garmin", "garmin-3", _day(3), 30)

    def import_workouts():
        token = csrf_token(two_devices, "/experiments/1")
        two_devices.post("/experiments/1/import-workouts", data={"_csrf_token": token}, follow_redirects=False)

    import_workouts()
    oura_only = [
        {"date": _day(2), "value": 40, "notes": "Oura: running", "source": "oura", "source_ref": "oura-2"},
    ]
    assert _entries() == oura_only

    token = csrf_token(two_devices, "/settings?tab=integrations")
    two_devices.post("/settings/wearables/primary", data={"primary_source": "garmin", "_csrf_token": token})
    assert _entries() == oura_only

    import_workouts()
    assert _entries() == [
        {"date": _day(3), "value": 30, "notes": "Garmin: running", "source": "garmin", "source_ref": "garmin-3"},
        *oura_only,
    ]


def test_the_primary_source_travels_in_an_export_and_a_bad_value_does_not(two_devices, tmp_path):
    from app.services.data_transfer import _stage, export_document

    _set_primary("garmin")
    document = _with_db(export_document)
    assert document["settings"]["wearable_primary_source"] == "garmin"

    def staged_setting(value: str, name: str) -> list[dict]:
        bundle = tmp_path / f"{name}.json"
        bundle.write_text(
            json.dumps({**document, "settings": {**document["settings"], "wearable_primary_source": value}})
        )
        staged = tmp_path / f"{name}.db"
        asyncio.run(_stage(bundle, staged))
        with closing(sqlite3.connect(staged)) as conn:
            return conn.execute("SELECT value FROM app_settings WHERE key = 'wearable_primary_source'").fetchall()

    assert staged_setting("garmin", "good") == [("garmin",)]
    assert staged_setting("fitbit", "bad") == []
