"""The `garmin_sync` job: Garmin days, workouts and fitness readings into the wearable tables.

Garmin is replaced by `FakeGarminApi`, a stand-in for the `garminconnect`
0.3.22 `Garmin` object whose methods answer with synthetic responses shaped
like the library's (field names from `garminconnect/typed.py`). The real
adapter (`app.services.garmin_client`) reads them, so the column mapping, the
unit conversions and the translation of library errors are all on the path.
"""

import asyncio
import json
import logging
import sqlite3
from datetime import date

import aiosqlite
import pytest
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

import app.services.garmin as garmin
from app.services.encryption import decrypt, encrypt
from app.services.garmin_client import GarminSession, NeedsMfa, SignedIn
from app.services.garmin_sync import GarminNotConnected, sync_garmin
from tests.helpers import csrf_token, user_db_path

TODAY = date(2026, 12, 9)
BUNDLE = '{"di_token": "synthetic-di-token-77", "di_refresh_token": "synthetic-refresh-77"}'
NEW_BUNDLE = '{"di_token": "synthetic-di-token-91", "di_refresh_token": "synthetic-refresh-91"}'
PASSWORD = "Synthetic-Garmin-Pa55word-8R"  # pragma: allowlist secret - synthetic fixture
TAB = "/settings?tab=integrations"

# Why: Garmin writes `*TimestampLocal` as local wall time read as UTC; this is 2026-12-09 07:00.
WAKE_MILLIS = 1796886000000
BED_MILLIS = WAKE_MILLIS - 8 * 3600 * 1000 - 30 * 60 * 1000


def _summary(day: str, **overrides) -> dict:
    summary = {
        "calendarDate": day,
        "totalSteps": 10234,
        "activeKilocalories": 512.0,
        "totalKilocalories": 2410.0,
        "moderateIntensityMinutes": 22,
        "vigorousIntensityMinutes": 9,
        "restingHeartRate": 51,
        "minHeartRate": 46,
        "highStressDuration": 1800,
        "mediumStressDuration": 3600,
        "lowStressDuration": 7200,
        "restStressDuration": 25200,
        "averageStressLevel": 31,
        "bodyBatteryAtWakeTime": 82,
        "bodyBatteryHighestValue": 88,
        "bodyBatteryLowestValue": 24,
        "bodyBatteryChargedValue": 61,
        "bodyBatteryDrainedValue": 64,
        "privacyProtected": False,
    }
    summary.update(overrides)
    return summary


def _sleep(day: str) -> dict:
    return {
        "dailySleepDTO": {
            "calendarDate": day,
            "sleepTimeSeconds": 27000,
            "deepSleepSeconds": 5400,
            "lightSleepSeconds": 14400,
            "remSleepSeconds": 7200,
            "awakeSleepSeconds": 1800,
            "sleepStartTimestampLocal": BED_MILLIS,
            "sleepEndTimestampLocal": WAKE_MILLIS,
            "averageRespirationValue": 14.5,
            "averageSpO2Value": 95.0,
            "lowestSpO2Value": 89.0,
            "sleepScores": {"overall": {"value": 84, "qualifierKey": "GOOD"}},
        }
    }


def _hrv(day: str) -> dict:
    return {"hrvSummary": {"calendarDate": day, "lastNightAvg": 58.0, "weeklyAvg": 55.0, "status": "BALANCED"}}


def _readiness(day: str) -> list:
    return [
        {"calendarDate": day, "score": 40, "recoveryTime": 900, "inputContext": "UPDATE_REALTIME_VARIABLES"},
        {"calendarDate": day, "score": 71, "recoveryTime": 330, "inputContext": "AFTER_WAKEUP_RESET"},
    ]


def _activity(activity_id: int, start: str, type_key: str = "running", seconds: float = 2730.0) -> dict:
    return {
        "activityId": activity_id,
        "activityName": "Synthetic run",
        "startTimeLocal": start,
        "activityType": {"typeKey": type_key},
        "duration": seconds,
        "distance": 7520.5,
        "calories": 455.0,
        "averageHR": 148.0,
        "maxHR": 171.0,
        "aerobicTrainingEffect": 3.4,
        "anaerobicTrainingEffect": 1.2,
        "activityTrainingLoad": 112.6,
        "directWorkoutRpe": 70,
        "directWorkoutFeel": 75,
    }


def _training_status(vo2max: float | None = 52.3) -> dict:
    vo2 = {"generic": {"vo2MaxPreciseValue": vo2max, "vo2MaxValue": round(vo2max)}} if vo2max is not None else {}
    return {
        "mostRecentVO2Max": vo2,
        "mostRecentTrainingStatus": {
            "latestTrainingStatusData": {
                "3333": {"trainingStatusFeedbackPhrase": "MAINTAINING_1", "primaryTrainingDevice": False},
                "4444": {
                    "trainingStatusFeedbackPhrase": "PRODUCTIVE_3",
                    "primaryTrainingDevice": True,
                    "acuteTrainingLoadDTO": {"dailyTrainingLoadAcute": 640, "dailyTrainingLoadChronic": 520},
                },
            }
        },
        "mostRecentTrainingLoadBalance": {
            "metricsTrainingLoadBalanceDTOMap": {
                "4444": {"trainingBalanceFeedbackPhrase": "AEROBIC_HIGH_SHORTAGE", "primaryTrainingDevice": True}
            }
        },
    }


class FakeGarminApi:
    """Library-shaped answers per day; a day missing from `days` answers like a day the watch was not worn."""

    def __init__(self):
        self.days: dict[str, dict] = {}
        self.activities: list[dict] = []
        self.training_status = _training_status()
        self.fitness_age = {"chronologicalAge": 41, "fitnessAge": 36.42}
        self.endurance = {"overallScore": 6120}
        self.hill = {"overallScore": 58}
        self.lactate = {"speed_and_heart_rate": {"speed": 0.3333333, "heartRate": 166}, "power": {}}
        self.ftp = {"functionalThresholdPower": 251}
        self.fail: dict[str, Exception] = {}
        self.calls: list[tuple] = []

    def add_day(self, day: str, **summary_overrides) -> None:
        self.days[day] = {
            "get_user_summary": _summary(day, **summary_overrides),
            "get_sleep_data": _sleep(day),
            "get_hrv_data": _hrv(day),
            "get_training_readiness": _readiness(day),
        }

    def _answer(self, name, *args, default=None):
        self.calls.append((name, *args))
        if name in self.fail:
            raise self.fail[name]
        return default

    def _day(self, name, day):
        self._answer(name, day)
        if day not in self.days:
            if name == "get_user_summary":
                raise GarminConnectConnectionError("No data received from server")
            return {} if name != "get_hrv_data" else None
        return self.days[day][name]

    def get_user_summary(self, day):
        return self._day("get_user_summary", day)

    def get_sleep_data(self, day):
        return self._day("get_sleep_data", day)

    def get_hrv_data(self, day):
        return self._day("get_hrv_data", day)

    def get_training_readiness(self, day):
        return self._day("get_training_readiness", day)

    def get_activities_by_date(self, start, end):
        self._answer("get_activities_by_date", start, end)
        return [item for item in self.activities if start <= item["startTimeLocal"][:10] <= end]

    def get_training_status(self, day):
        return self._answer("get_training_status", day, default=self.training_status)

    def get_fitnessage_data(self, day):
        return self._answer("get_fitnessage_data", day, default=self.fitness_age)

    def get_endurance_score(self, day):
        return self._answer("get_endurance_score", day, default=self.endurance)

    def get_hill_score(self, day):
        return self._answer("get_hill_score", day, default=self.hill)

    def get_lactate_threshold(self):
        return self._answer("get_lactate_threshold", default=self.lactate)

    def get_cycling_ftp(self):
        return self._answer("get_cycling_ftp", default=self.ftp)


class FakeClient:
    def __init__(self, api):
        self.api = api
        self.opened = 0

    def open_session(self, token_bundle):
        self.opened += 1
        return GarminSession(api=self.api, token_bundle=token_bundle)


@pytest.fixture
def api(monkeypatch):
    fake_api = FakeGarminApi()
    client = FakeClient(fake_api)
    monkeypatch.setattr(garmin, "garmin_client", lambda: client)
    return fake_api


async def _db(path):
    from app.migrations.runner import run_migrations

    db = await aiosqlite.connect(path)
    db.row_factory = aiosqlite.Row
    await run_migrations(db)
    return db


async def _connect_garmin(db):
    await db.execute(
        "INSERT INTO integrations (provider, client_id, client_secret_enc, access_token_enc, status) "
        "VALUES ('garmin', '', '', ?, 'connected')",
        (encrypt(BUNDLE),),
    )
    await db.commit()


def _run(tmp_path, scenario):
    async def wrapped():
        db = await _db(tmp_path / "garmin.db")
        try:
            await _connect_garmin(db)
            return await scenario(db)
        finally:
            await db.close()

    return asyncio.run(wrapped())


async def _rows(db, sql, *args):
    return [dict(row) for row in await db.execute_fetchall(sql, args)]


def test_a_day_maps_every_column_with_its_unit(tmp_path, api):
    api.add_day("2026-12-09")

    async def scenario(db):
        result = await sync_garmin(db, 1, today=TODAY)
        return result, await _rows(db, "SELECT * FROM wearable_daily")

    result, rows = _run(tmp_path, scenario)

    assert result.days == 1
    assert len(rows) == 1
    row = rows[0]
    assert row["date"] == "2026-12-09"
    assert row["source"] == "garmin"
    assert {key: row[key] for key in ("sleep_score", "sleep_hours", "deep_sleep_hours", "rem_sleep_hours")} == {
        "sleep_score": 84,
        "sleep_hours": 7.5,
        "deep_sleep_hours": 1.5,
        "rem_sleep_hours": 2.0,
    }
    assert (row["light_sleep_hours"], row["awake_hours"]) == (4.0, 0.5)
    assert (row["bedtime"], row["wake_time"]) == ("22:30", "07:00")
    assert (row["sleep_respiration"], row["spo2_avg"], row["spo2_low"]) == (14.5, 95.0, 89.0)
    assert (row["resting_hr"], row["lowest_hr"], row["hrv_avg"], row["hrv_status"]) == (51, 46, 58.0, "balanced")
    assert row["readiness_score"] == 71, "the morning Training Readiness, not a later update"
    assert row["recovery_hours"] == 5.5, "Garmin's recovery time is in minutes"
    assert (row["body_battery_morning"], row["body_battery_high"], row["body_battery_low"]) == (82, 88, 24)
    assert (row["body_battery_charged"], row["body_battery_drained"]) == (61, 64)
    assert (row["steps"], row["active_calories"], row["total_calories"]) == (10234, 512.0, 2410.0)
    assert (row["intensity_minutes_moderate"], row["intensity_minutes_vigorous"]) == (22, 9)
    assert (row["stress_high_min"], row["stress_medium_min"], row["stress_low_min"], row["stress_rest_min"]) == (
        30.0,
        60.0,
        120.0,
        420.0,
    ), "Garmin counts stress in seconds; the columns hold minutes"
    assert row["stress_avg"] == 31
    assert row["floors"] is None, "a day without floors keeps the column empty"
    assert row["activity_score"] is None


def test_body_battery_never_stands_in_for_readiness(tmp_path, api):
    api.add_day("2026-12-09", floorsAscended=12.0, averageStressLevel=-1)
    api.days["2026-12-09"]["get_training_readiness"] = []

    async def scenario(db):
        await sync_garmin(db, 1, today=TODAY)
        return (await _rows(db, "SELECT * FROM wearable_daily"))[0]

    row = _run(tmp_path, scenario)

    assert row["readiness_score"] is None
    assert row["recovery_hours"] is None
    assert row["body_battery_morning"] == 82
    assert row["floors"] == 12.0
    assert row["stress_avg"] is None, "Garmin's -1 means too little data, not a stress level"


def test_workouts_map_with_their_units(tmp_path, api):
    api.add_day("2026-12-09")
    api.activities = [_activity(9001, "2026-12-09 06:15:00")]

    async def scenario(db):
        await sync_garmin(db, 1, today=TODAY)
        return await _rows(db, "SELECT * FROM wearable_workouts")

    (workout,) = _run(tmp_path, scenario)

    assert (workout["source"], workout["source_id"], workout["date"]) == ("garmin", "9001", "2026-12-09")
    assert workout["activity"] == "running"
    assert workout["start_datetime"] == "2026-12-09T06:15:00"
    assert workout["end_datetime"] == "2026-12-09T07:00:30"
    assert workout["duration_minutes"] == 46, "2730 seconds round to 46 minutes"
    assert (workout["distance_meters"], workout["calories"]) == (7520.5, 455.0)
    assert (workout["avg_hr"], workout["max_hr"]) == (148.0, 171.0)
    assert (workout["aerobic_effect"], workout["anaerobic_effect"], workout["training_load"]) == (3.4, 1.2, 112.6)
    assert (workout["perceived_effort"], workout["feel"]) == (7, 4)


def test_fitness_readings_map_and_vo2max_may_be_missing(tmp_path, api):
    api.add_day("2026-12-09")
    api.training_status = _training_status(vo2max=None)
    api.hill = {}

    async def scenario(db):
        result = await sync_garmin(db, 1, today=TODAY)
        return result, await _rows(db, "SELECT date, metric, value, label FROM wearable_fitness ORDER BY metric")

    result, rows = _run(tmp_path, scenario)

    assert result.fitness == "fetched"
    readings = {row["metric"]: (row["value"], row["label"]) for row in rows}
    assert readings == {
        "acute_load": (640.0, None),
        "chronic_load": (520.0, None),
        "cycling_ftp": (251.0, None),
        "endurance_score": (6120.0, None),
        "fitness_age": (36.4, None),
        "lactate_threshold_hr": (166.0, None),
        "lactate_threshold_pace": (300.0, None),
        "load_balance": (None, "aerobic_high_shortage"),
        "training_status": (None, "productive"),
    }, "no VO2 max and no hill score store no row; the primary training device's status wins"
    assert {row["date"] for row in rows} == {"2026-12-09"}


def test_fitness_is_read_once_a_day_and_stored_only_when_it_changes(tmp_path, api):
    api.add_day("2026-12-08")
    api.add_day("2026-12-09")
    api.add_day("2026-12-10")
    api.add_day("2026-12-11")

    async def scenario(db):
        await sync_garmin(db, 1, today=date(2026, 12, 9))
        calls_after_first = [call for call in api.calls if call[0] == "get_training_status"]
        await sync_garmin(db, 1, today=date(2026, 12, 9))
        calls_after_second = [call for call in api.calls if call[0] == "get_training_status"]
        await sync_garmin(db, 1, today=date(2026, 12, 10))
        api.training_status = _training_status(vo2max=53.1)
        await sync_garmin(db, 1, today=date(2026, 12, 11))
        vo2 = await _rows(db, "SELECT date, value FROM wearable_fitness WHERE metric = 'vo2max' ORDER BY date")
        total = await _rows(db, "SELECT COUNT(*) AS n FROM wearable_fitness")
        return calls_after_first, calls_after_second, vo2, total[0]["n"]

    first, second, vo2, total = _run(tmp_path, scenario)

    assert len(first) == len(second) == 1, "a second sync on the same day reads no fitness"
    assert vo2 == [{"date": "2026-12-09", "value": 52.3}, {"date": "2026-12-11", "value": 53.1}]
    assert total == 12, "11 readings on 2026-12-09, none on 2026-12-10 and only the new VO2 max on 2026-12-11"


def test_a_rerun_changes_nothing(tmp_path, api):
    for day in ("2026-12-07", "2026-12-08", "2026-12-09"):
        api.add_day(day)
    api.activities = [_activity(9001, "2026-12-08 18:00:00"), _activity(9002, "2026-12-09 06:15:00")]

    async def snapshot(db):
        return {
            table: await _rows(db, f"SELECT * FROM {table} ORDER BY id")  # noqa: S608 - fixed table names
            for table in ("wearable_daily", "wearable_workouts", "wearable_fitness", "wearable_monthly")
        }

    async def scenario(db):
        await sync_garmin(db, 3, today=TODAY)
        first = await snapshot(db)
        await sync_garmin(db, 3, today=TODAY)
        return first, await snapshot(db)

    first, second = _run(tmp_path, scenario)

    assert len(first["wearable_daily"]) == 3
    assert len(first["wearable_workouts"]) == 2
    assert second == first


def test_days_back_reads_that_many_days_newest_first(tmp_path, api):
    async def scenario(db):
        return await sync_garmin(db, 3, today=TODAY)

    result = _run(tmp_path, scenario)

    days = [call[1] for call in api.calls if call[0] == "get_user_summary"]
    assert days == ["2026-12-09", "2026-12-08", "2026-12-07"]
    assert ("get_activities_by_date", "2026-12-07", "2026-12-09") in api.calls
    assert result.days == 0, "days Garmin has nothing for write no empty rows"
    assert result.complete is False


def test_a_group_garmin_cannot_answer_keeps_its_columns(tmp_path, api):
    api.add_day("2026-12-09")

    async def scenario(db):
        await sync_garmin(db, 1, today=TODAY)
        api.days["2026-12-09"]["get_user_summary"] = _summary("2026-12-09", totalSteps=12000)
        api.fail["get_sleep_data"] = GarminConnectConnectionError("HTTP 500")
        result = await sync_garmin(db, 1, today=TODAY)
        return result, (await _rows(db, "SELECT * FROM wearable_daily"))[0]

    result, row = _run(tmp_path, scenario)

    assert result.failed_groups == ("sleep",)
    assert result.complete is False
    assert row["steps"] == 12000
    assert (row["sleep_score"], row["sleep_hours"]) == (84, 7.5)


def test_the_month_is_recomputed_from_garmin_days(tmp_path, api):
    api.add_day("2026-12-08", totalSteps=8000)
    api.add_day("2026-12-09", totalSteps=12001)

    async def scenario(db):
        await sync_garmin(db, 2, today=TODAY)
        return await _rows(db, "SELECT * FROM wearable_monthly")

    (month,) = _run(tmp_path, scenario)

    assert (month["month"], month["source"]) == ("2026-12", "garmin")
    assert (month["steps"], month["sleep_score"], month["readiness_score"]) == (10000, 84, 71)
    assert month["stress_high_min"] == 60.0, "stress minutes add up over the month"


@pytest.mark.parametrize(("primary", "fed"), [("garmin", True), ("oura", False)])
def test_only_primary_source_workouts_feed_experiments(tmp_path, api, primary, fed):
    api.add_day("2026-12-09")
    api.activities = [_activity(9002, "2026-12-09 06:15:00")]

    async def scenario(db):
        await db.execute("INSERT INTO app_settings (key, value) VALUES ('wearable_primary_source', ?)", (primary,))
        await db.execute(
            "INSERT INTO experiments (title, start_date, num_weeks, status) VALUES ('Run more', '2026-12-07', 4, 'active')"
        )
        await db.execute(
            "INSERT INTO experiment_activity_types (experiment_id, name, kind, source_match) "
            "VALUES (1, 'Running', 'duration', 'running')"
        )
        await db.commit()
        await sync_garmin(db, 1, today=TODAY)
        await sync_garmin(db, 1, today=TODAY)
        return await _rows(db, "SELECT date, value, source, source_ref FROM experiment_entries")

    entries = _run(tmp_path, scenario)

    expected = [{"date": "2026-12-09", "value": 46, "source": "garmin", "source_ref": "9002"}] if fed else []
    assert entries == expected


def test_a_refused_token_stops_the_sync_and_asks_for_a_reconnect(tmp_path, api, caplog):
    caplog.set_level(logging.DEBUG)
    api.add_day("2026-12-09")
    api.add_day("2026-12-08")
    api.fail["get_hrv_data"] = GarminConnectAuthenticationError(f"401 token {BUNDLE}")

    async def scenario(db):
        with pytest.raises(GarminNotConnected) as raised:
            await sync_garmin(db, 2, today=TODAY)
        calls = len(api.calls)
        with pytest.raises(GarminNotConnected):
            await sync_garmin(db, 2, today=TODAY)
        status = (await _rows(db, "SELECT status FROM integrations WHERE provider = 'garmin'"))[0]["status"]
        return raised.value, calls, len(api.calls), status

    error, calls_before, calls_after, status = _run(tmp_path, scenario)

    assert status == "error"
    assert calls_after == calls_before, "a refused token makes no further Garmin calls"
    assert "synthetic-di-token-77" not in str(error)
    assert "synthetic-di-token-77" not in caplog.text


def test_a_throttle_keeps_the_days_already_read(tmp_path, api):
    api.add_day("2026-12-09")
    api.add_day("2026-12-08")

    original = api.get_user_summary

    def throttled(day):
        if day == "2026-12-08":
            raise GarminConnectTooManyRequestsError("429")
        return original(day)

    api.get_user_summary = throttled

    async def scenario(db):
        from app.services.garmin_client import GarminRateLimited

        with pytest.raises(GarminRateLimited):
            await sync_garmin(db, 2, today=TODAY)
        status = (await _rows(db, "SELECT status FROM integrations WHERE provider = 'garmin'"))[0]["status"]
        return status, await _rows(db, "SELECT date FROM wearable_daily")

    status, rows = _run(tmp_path, scenario)

    assert status == "connected"
    assert rows == [{"date": "2026-12-09"}]


def test_an_interrupted_sync_keeps_the_months_and_workouts_already_read(tmp_path, api):
    for day in ("2026-12-02", "2026-12-01", "2026-11-30", "2026-11-29"):
        api.add_day(day)
    api.activities = [_activity(9001, "2026-11-30 18:00:00")]
    original = api.get_user_summary

    def throttled(day):
        if day == "2026-11-29":
            raise GarminConnectTooManyRequestsError("429")
        return original(day)

    api.get_user_summary = throttled

    async def scenario(db):
        from app.services.garmin_client import GarminRateLimited

        with pytest.raises(GarminRateLimited):
            await sync_garmin(db, 4, today=date(2026, 12, 2))
        months = await _rows(db, "SELECT month, steps FROM wearable_monthly ORDER BY month")
        workouts = await _rows(db, "SELECT source_id FROM wearable_workouts")
        return months, workouts

    months, workouts = _run(tmp_path, scenario)

    assert months == [{"month": "2026-11", "steps": 10234}, {"month": "2026-12", "steps": 10234}]
    assert workouts == [{"source_id": "9001"}]


def test_a_throttle_on_the_last_fitness_read_keeps_the_workouts_and_reads_fitness_again(tmp_path, api):
    api.add_day("2026-12-09")
    api.activities = [_activity(9001, "2026-12-09 06:15:00")]
    api.fail["get_cycling_ftp"] = GarminConnectTooManyRequestsError("429")

    async def scenario(db):
        from app.db import get_setting
        from app.services.garmin_client import GarminRateLimited

        with pytest.raises(GarminRateLimited):
            await sync_garmin(db, 1, today=TODAY)
        workouts = await _rows(db, "SELECT source_id FROM wearable_workouts")
        months = await _rows(db, "SELECT month FROM wearable_monthly")
        return workouts, months, await get_setting(db, "garmin_fitness_last_day", "")

    workouts, months, fitness_day = _run(tmp_path, scenario)

    assert workouts == [{"source_id": "9001"}]
    assert months == [{"month": "2026-12"}]
    assert fitness_day == "", "a throttled fitness read is tried again on the next sync"


def test_a_garmin_that_answers_nothing_fails_the_sync_and_stamps_nothing(tmp_path, api):
    for name in (
        "get_user_summary",
        "get_sleep_data",
        "get_hrv_data",
        "get_training_readiness",
        "get_activities_by_date",
        "get_training_status",
        "get_fitnessage_data",
        "get_endurance_score",
        "get_hill_score",
        "get_lactate_threshold",
        "get_cycling_ftp",
    ):
        api.fail[name] = GarminConnectConnectionError("Connection refused")
    api.add_day("2026-12-09")

    async def scenario(db):
        from app.db import get_setting
        from app.services.garmin_client import GarminUnavailable

        with pytest.raises(GarminUnavailable):
            await sync_garmin(db, 2, today=TODAY)
        integration = (await _rows(db, "SELECT status, last_sync_at FROM integrations"))[0]
        return integration, await get_setting(db, "garmin_fitness_last_day", "")

    integration, fitness_day = _run(tmp_path, scenario)

    assert integration == {"status": "connected", "last_sync_at": ""}
    assert fitness_day == ""


def test_a_disconnect_stops_a_running_sync_at_the_next_read(tmp_path, api):
    for day in ("2026-12-09", "2026-12-08", "2026-12-07"):
        api.add_day(day)
    original = api.get_user_summary

    def disconnect_while_reading(day):
        with sqlite3.connect(tmp_path / "garmin.db") as other:
            other.execute("DELETE FROM integrations WHERE provider = 'garmin'")
        return original(day)

    api.get_user_summary = disconnect_while_reading

    async def scenario(db):
        with pytest.raises(GarminNotConnected):
            await sync_garmin(db, 3, today=TODAY)
        return await _rows(db, "SELECT date FROM wearable_daily")

    rows = _run(tmp_path, scenario)

    daily = {"get_user_summary", "get_sleep_data", "get_hrv_data", "get_training_readiness"}
    assert {call[1] for call in api.calls if call[0] in daily} == {"2026-12-09"}
    assert not any(call[0] == "get_training_status" for call in api.calls)
    assert rows == [], "a day read after the disconnect is not written"


def test_a_refusal_of_old_tokens_leaves_a_new_connection_alone(tmp_path, api):
    api.add_day("2026-12-09")
    original = api.get_user_summary

    def reconnect_while_reading(day):
        with sqlite3.connect(tmp_path / "garmin.db") as other:
            other.execute(
                "UPDATE integrations SET access_token_enc = ? WHERE provider = 'garmin'",
                (encrypt('{"di_token": "synthetic-new-token"}'),),
            )
        return original(day)

    api.get_user_summary = reconnect_while_reading
    api.fail["get_hrv_data"] = GarminConnectAuthenticationError("401")

    async def scenario(db):
        with pytest.raises(GarminNotConnected):
            await sync_garmin(db, 1, today=TODAY)
        return (await _rows(db, "SELECT status FROM integrations"))[0]["status"]

    assert _run(tmp_path, scenario) == "connected"


class RefreshingClient(FakeClient):
    """Opens the session with a refreshed bundle, as Garmin does when it renews a token."""

    def open_session(self, token_bundle):
        super().open_session(token_bundle)
        return GarminSession(api=self.api, token_bundle=NEW_BUNDLE)


def test_a_refreshed_bundle_is_stored_and_the_sync_runs_to_the_end(tmp_path, api, monkeypatch):
    api.add_day("2026-12-09")
    api.activities = [_activity(9001, "2026-12-09 06:15:00")]
    monkeypatch.setattr(garmin, "garmin_client", lambda: RefreshingClient(api))

    async def scenario(db):
        await sync_garmin(db, 1, today=TODAY)
        integration = (await _rows(db, "SELECT status, access_token_enc FROM integrations"))[0]
        days = await _rows(db, "SELECT date FROM wearable_daily")
        workouts = await _rows(db, "SELECT date FROM wearable_workouts")
        return integration, days, workouts

    integration, days, workouts = _run(tmp_path, scenario)

    assert integration["status"] == "connected"
    assert decrypt(integration["access_token_enc"]) == NEW_BUNDLE
    assert days == [{"date": "2026-12-09"}]
    assert len(workouts) == 1


def test_a_session_shows_no_token_in_its_repr():
    session = GarminSession(api=object(), token_bundle=BUNDLE)

    assert "synthetic-di-token-77" not in repr(session)
    assert "synthetic-di-token-77" not in repr(garmin.OpenedSession(session, encrypt(BUNDLE)))


def test_a_sign_in_result_shows_no_token_or_cookie_in_its_repr():
    assert "synthetic-di-token-77" not in repr(SignedIn(token_bundle=BUNDLE))
    assert "synthetic-cookie-55" not in repr(NeedsMfa(pending_state={"cookies": {"SESSION": "synthetic-cookie-55"}}))


class ReconnectingClient(FakeClient):
    """Opens the session while the account connects again with new tokens, then hands back `returned_bundle`."""

    def __init__(self, api, db_path, returned_bundle):
        super().__init__(api)
        self.db_path = db_path
        self.returned_bundle = returned_bundle

    def open_session(self, token_bundle):
        with sqlite3.connect(self.db_path) as other:
            other.execute(
                "UPDATE integrations SET access_token_enc = ? WHERE provider = 'garmin'", (encrypt(NEW_BUNDLE),)
            )
        return GarminSession(api=self.api, token_bundle=self.returned_bundle)


@pytest.mark.parametrize(
    ("returned_bundle", "refused"),
    [(BUNDLE, True), (BUNDLE.replace("77", "78"), False)],
    ids=["same-bundle-refused", "refreshed-bundle"],
)
def test_a_reconnect_while_the_session_opens_leaves_the_new_connection_alone(
    tmp_path, api, monkeypatch, returned_bundle, refused
):
    api.add_day("2026-12-09")
    api.activities = [_activity(9001, "2026-12-09 06:15:00")]
    if refused:
        for name in ("get_activities_by_date", "get_user_summary", "get_hrv_data"):
            api.fail[name] = GarminConnectAuthenticationError("401")
    client = ReconnectingClient(api, tmp_path / "garmin.db", returned_bundle)
    monkeypatch.setattr(garmin, "garmin_client", lambda: client)

    async def scenario(db):
        with pytest.raises(GarminNotConnected):
            await sync_garmin(db, 1, today=TODAY)
        integration = (await _rows(db, "SELECT status, access_token_enc FROM integrations"))[0]
        written = await _rows(db, "SELECT date FROM wearable_daily UNION ALL SELECT date FROM wearable_workouts")
        return integration, written

    integration, written = _run(tmp_path, scenario)

    assert integration["status"] == "connected"
    assert decrypt(integration["access_token_enc"]) == NEW_BUNDLE, "the new connection keeps its own tokens"
    assert api.calls == [], "nothing is read through the old session"
    assert written == []


def _post(client, path, data=None):
    token = csrf_token(client, TAB)
    return client.post(path, data={"_csrf_token": token, **(data or {})}, follow_redirects=False)


def _jobs() -> list[dict]:
    with sqlite3.connect(user_db_path()) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT kind, payload_json, status FROM jobs ORDER BY id")]


@pytest.fixture
def clean(auth_client):
    def clear():
        with sqlite3.connect(user_db_path()) as db:
            db.execute("DELETE FROM jobs")
            db.execute("DELETE FROM integrations WHERE provider = 'garmin'")
            db.commit()

    clear()
    yield
    clear()


@pytest.fixture
def signs_in(monkeypatch):
    from app.services.garmin_client import SignedIn

    class SignIn:
        def start_sign_in(self, email, password):
            return SignedIn(token_bundle=BUNDLE)

    monkeypatch.setattr(garmin, "garmin_client", lambda: SignIn())
    garmin._attempts.clear()
    yield
    garmin._attempts.clear()


def test_connecting_queues_a_90_day_backfill(auth_client, clean, signs_in):
    response = _post(auth_client, "/settings/garmin/connect", {"email": "runner@example.com", "password": PASSWORD})

    assert response.status_code == 303
    assert "job_id=" in response.headers["location"]
    assert [(job["kind"], json.loads(job["payload_json"])) for job in _jobs()] == [
        ("garmin_sync", {"days_back": 90, "trigger": "manual"})
    ]
    assert PASSWORD not in repr(_jobs())


def test_connecting_with_a_code_queues_a_90_day_backfill(auth_client, clean, monkeypatch):
    from app.services.garmin_client import NeedsMfa, SignedIn

    class SignInWithCode:
        def start_sign_in(self, email, password):
            return NeedsMfa(pending_state={"synthetic": "pending"})

        def finish_sign_in(self, pending_state, code):
            return SignedIn(token_bundle=BUNDLE)

    monkeypatch.setattr(garmin, "garmin_client", lambda: SignInWithCode())
    garmin._attempts.clear()
    try:
        _post(auth_client, "/settings/garmin/connect", {"email": "runner@example.com", "password": PASSWORD})
        assert _jobs() == []
        response = _post(auth_client, "/settings/garmin/mfa", {"code": "123456"})
    finally:
        garmin._attempts.clear()
        garmin.forget_pending_sign_in("")

    assert "job_id=" in response.headers["location"]
    assert [(job["kind"], json.loads(job["payload_json"])) for job in _jobs()] == [
        ("garmin_sync", {"days_back": 90, "trigger": "manual"})
    ]


def test_sync_now_queues_the_last_3_days_once(auth_client, clean, signs_in):
    _post(auth_client, "/settings/garmin/connect", {"email": "runner@example.com", "password": PASSWORD})
    with sqlite3.connect(user_db_path()) as db:
        db.execute("DELETE FROM jobs")
        db.commit()

    card = auth_client.get(TAB).text
    assert 'action="/settings/garmin/sync"' in card
    nonce = "a" * 32
    first = _post(auth_client, "/settings/garmin/sync", {"job_nonce": nonce})
    again = _post(auth_client, "/settings/garmin/sync", {"job_nonce": nonce})

    assert first.status_code == again.status_code == 303
    assert "msg=Garmin+sync+queued" in first.headers["location"]
    assert [(job["kind"], json.loads(job["payload_json"])) for job in _jobs()] == [
        ("garmin_sync", {"days_back": 3, "trigger": "manual"})
    ]


def test_sync_now_without_a_connection_queues_nothing(auth_client, clean):
    response = _post(auth_client, "/settings/garmin/sync", {"job_nonce": "b" * 32})

    assert "err=Garmin+is+not+connected" in response.headers["location"]
    assert _jobs() == []


def test_one_queued_garmin_sync_waits_behind_a_running_one(tmp_path):
    from app.services.job_producers import enqueue_garmin_sync_job
    from app.services.jobs import claim_next_job

    async def scenario():
        db = await _db(tmp_path / "queue.db")
        try:
            first = await enqueue_garmin_sync_job(db, trigger="manual", days_back=3, idempotency_key="garmin:1")
            covered = await enqueue_garmin_sync_job(db, trigger="manual", days_back=3, idempotency_key="garmin:2")
            await claim_next_job(db, "worker")
            successor = await enqueue_garmin_sync_job(db, trigger="manual", days_back=3, idempotency_key="garmin:3")
            coalesced = await enqueue_garmin_sync_job(db, trigger="manual", days_back=2, idempotency_key="garmin:4")
            with pytest.raises(sqlite3.IntegrityError):
                await db.execute(
                    "INSERT INTO jobs (kind, payload_json, run_after) "
                    "VALUES ('garmin_sync', '{\"days_back\":3,\"trigger\":\"manual\"}', '2026-12-09')"
                )
            rows = await _rows(db, "SELECT id, status FROM jobs ORDER BY id")
            return first, covered, successor, coalesced, rows
        finally:
            await db.close()

    first, covered, successor, coalesced, rows = asyncio.run(scenario())

    assert covered.job_id == first.job_id
    assert coalesced.job_id == successor.job_id
    assert [row["status"] for row in rows] == ["running", "queued"]


def test_sync_now_behind_a_running_backfill_queues_one_that_covers_it(tmp_path):
    from app.services.job_producers import enqueue_garmin_sync_job
    from app.services.jobs import claim_next_job, fail_job, get_job

    async def scenario():
        db = await _db(tmp_path / "queue.db")
        try:
            await enqueue_garmin_sync_job(db, trigger="manual", days_back=90, idempotency_key="garmin:backfill")
            running = await claim_next_job(db, "worker")
            successor = await enqueue_garmin_sync_job(db, trigger="manual", days_back=3, idempotency_key="garmin:now")
            failed = await fail_job(db, running["id"], running["claim_token"], "Garmin throttled")
            return (
                json.loads((await get_job(db, successor.job_id))["payload_json"]),
                failed,
                await get_job(db, successor.job_id),
            )
        finally:
            await db.close()

    payload, failed, successor = asyncio.run(scenario())

    assert payload == {"days_back": 90, "trigger": "manual"}, "the successor covers the running backfill"
    assert failed == "failed", "the failed backfill leaves its retry to the successor that covers it"
    assert successor["status"] == "queued"


def test_a_partial_sync_shows_as_partial_in_the_jobs_list(tmp_path):
    from app.services.job_producers import enqueue_garmin_sync_job
    from app.services.jobs import claim_next_job, complete_job, get_job_status

    async def scenario():
        db = await _db(tmp_path / "queue.db")
        try:
            await enqueue_garmin_sync_job(db, trigger="manual", days_back=3, idempotency_key="garmin:1")
            running = await claim_next_job(db, "worker")
            await complete_job(db, running["id"], running["claim_token"], {"complete": False, "days": 2})
            return await get_job_status(db, running["id"])
        finally:
            await db.close()

    assert asyncio.run(scenario())["outcome"] == "partial"


def test_the_job_reports_counts_and_a_reconnect_in_plain_words(tmp_path, api):
    from app.services.job_handlers import handle_garmin_sync
    from app.services.job_worker import JobContext, VisibleJobError

    api.add_day(date.today().isoformat())

    async def scenario(db):
        context = JobContext(db=db, user_id="u", job_id=1, attempt=1)
        result = await handle_garmin_sync(context, {"days_back": 1, "trigger": "manual"})
        await db.execute("UPDATE integrations SET status = 'error' WHERE provider = 'garmin'")
        await db.commit()
        with pytest.raises(VisibleJobError) as raised:
            await handle_garmin_sync(context, {"days_back": 1, "trigger": "manual"})
        with pytest.raises(ValueError):
            await handle_garmin_sync(context, {"days_back": 91, "trigger": "manual"})
        return result, raised.value.public_error

    result, error = _run(tmp_path, scenario)

    assert result == {"complete": True, "days": 1, "failed_groups": [], "fitness": "fetched", "workouts_synced": True}
    assert "Connect it again" in error


def test_the_jobs_list_names_the_kind_in_polish():
    from app.i18n import reset_language, set_language
    from app.routers.jobs import _kind_label

    token = set_language("pl")
    try:
        label = _kind_label("garmin_sync")
    finally:
        reset_language(token)
    assert label == "Synchronizacja Garmin"
