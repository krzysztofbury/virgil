"""Partial Oura API failures must not overwrite stored metrics with NULLs."""

import asyncio
from datetime import date

import httpx
import pytest

from app.services.oura_api import (
    DAILY_ENDPOINT_ORDER,
    ENDPOINT_COLUMNS,
    OuraAuthError,
    OuraSyncResult,
    _fetch_optional,
    _upsert_daily,
    sync_oura_from_api,
)


def test_failed_endpoint_columns_preserved_in_db(tmp_path):
    """Existing sleep_score survives a sync where only daily_activity succeeded."""

    async def scenario():
        import aiosqlite

        from app.migrations.runner import run_migrations

        db = await aiosqlite.connect(tmp_path / "partial.db")
        db.row_factory = aiosqlite.Row
        await run_migrations(db)

        await _upsert_daily(db, "2026-07-01", {"sleep_score": 80, "steps": 1000}, set(DAILY_ENDPOINT_ORDER))
        await db.commit()

        await _upsert_daily(db, "2026-07-01", {"activity_score": 70, "steps": 5000}, {"daily_activity"})
        await db.commit()

        rows = await db.execute_fetchall("SELECT * FROM wearable_daily WHERE date = '2026-07-01'")
        row = dict(rows[0])
        await db.close()
        return row

    row = asyncio.run(scenario())
    assert row["sleep_score"] == 80, "Failed endpoint's column was overwritten"
    assert row["activity_score"] == 70
    assert row["steps"] == 5000


def test_a_complete_sync_replaces_every_stored_column(tmp_path):
    columns = [column for endpoint in DAILY_ENDPOINT_ORDER for column in ENDPOINT_COLUMNS[endpoint]]
    old = {column: 1 for column in columns}
    new = {column: 2 for column in columns}

    async def scenario():
        import aiosqlite

        from app.migrations.runner import run_migrations

        db = await aiosqlite.connect(tmp_path / "complete.db")
        db.row_factory = aiosqlite.Row
        await run_migrations(db)
        await _upsert_daily(db, "2026-07-01", old, set(DAILY_ENDPOINT_ORDER))
        await _upsert_daily(db, "2026-07-01", new, set(DAILY_ENDPOINT_ORDER))
        await db.commit()
        row = dict((await db.execute_fetchall("SELECT * FROM wearable_daily WHERE date = '2026-07-01'"))[0])
        await db.close()
        return row

    row = asyncio.run(scenario())
    assert {column: row[column] for column in columns} == new


def test_a_sync_where_every_endpoint_failed_raises_and_keeps_stored_days(tmp_path, monkeypatch):
    async def scenario():
        import aiosqlite

        from app.migrations.runner import run_migrations

        db = await aiosqlite.connect(tmp_path / "total-failure.db")
        db.row_factory = aiosqlite.Row
        await run_migrations(db)
        today = date.today().isoformat()
        await db.execute(
            "INSERT INTO wearable_daily (date, source, sleep_score, steps) VALUES (?, 'oura', 80, 1000)", (today,)
        )
        await db.commit()

        async def fake_token(_db):
            return "token"

        async def nothing_fetched(_token, _start, _end):
            return {today: {}}, set()

        monkeypatch.setattr("app.services.oura_api.ensure_valid_token", fake_token)
        monkeypatch.setattr("app.services.oura_api.fetch_oura_daily", nothing_fetched)

        try:
            with pytest.raises(RuntimeError, match="All Oura endpoints failed"):
                await sync_oura_from_api(db, days_back=1)
            return dict((await db.execute_fetchall("SELECT * FROM wearable_daily WHERE date = ?", (today,)))[0])
        finally:
            await db.close()

    row = asyncio.run(scenario())
    assert (row["sleep_score"], row["steps"]) == (80, 1000)


def test_partial_sync_preserves_failed_monthly_columns_and_uses_non_null_step_count(tmp_path, monkeypatch):
    async def scenario():
        import aiosqlite

        from app.migrations.runner import run_migrations

        db = await aiosqlite.connect(tmp_path / "monthly-partial.db")
        db.row_factory = aiosqlite.Row
        await run_migrations(db)
        today = date.today().isoformat()
        month = today[:7]
        other_day = f"{month}-02" if today.endswith("-01") else f"{month}-01"
        await db.execute(
            "INSERT INTO wearable_daily (date, source, sleep_score, steps) VALUES (?, 'oura', 80, 1000)",
            (today,),
        )
        await db.execute("INSERT INTO wearable_daily (date, source, sleep_score) VALUES (?, 'oura', 70)", (other_day,))
        await db.execute(
            "INSERT INTO wearable_monthly (month, source, sleep_score, activity_score, steps) VALUES (?, 'oura', 77, 60, 1000)",
            (month,),
        )
        await db.commit()

        async def fake_token(_db):
            return "token"

        async def fake_daily(_token, _start, _end):
            return {today: {"activity_score": 70, "steps": 5000}}, {"daily_activity"}

        async def fake_workouts(_token, _start, _end):
            assert db.in_transaction is False
            return []

        monkeypatch.setattr("app.services.oura_api.ensure_valid_token", fake_token)
        monkeypatch.setattr("app.services.oura_api.fetch_oura_daily", fake_daily)
        monkeypatch.setattr("app.services.oura_api.fetch_oura_workouts", fake_workouts)

        result = await sync_oura_from_api(db, days_back=1)
        monthly = dict((await db.execute_fetchall("SELECT * FROM wearable_monthly WHERE month = ?", (month,)))[0])
        daily = dict((await db.execute_fetchall("SELECT * FROM wearable_daily WHERE date = ?", (today,)))[0])
        await db.close()
        return result, monthly, daily

    result, monthly, daily = asyncio.run(scenario())
    assert result.failed_daily_endpoints == tuple(sorted(set(DAILY_ENDPOINT_ORDER) - {"daily_activity"}))
    assert monthly["sleep_score"] == 77, "a failed daily_sleep source must not rewrite its monthly aggregate"
    assert monthly["activity_score"] == 70
    assert monthly["steps"] == 5000, "NULL step rows must not dilute the monthly average"
    assert daily["sleep_score"] == 80


def test_workout_auth_failure_marks_integration_error_and_propagates(tmp_path, monkeypatch):
    async def scenario():
        import aiosqlite

        from app.migrations.runner import run_migrations

        db = await aiosqlite.connect(tmp_path / "workout-auth.db")
        db.row_factory = aiosqlite.Row
        await run_migrations(db)
        await db.execute(
            "INSERT INTO integrations (provider, client_id, client_secret_enc, status) "
            "VALUES ('oura', 'client', 'secret', 'connected')"
        )
        await db.commit()

        async def fake_token(_db):
            return "token"

        async def fake_daily(_token, _start, _end):
            return {date.today().isoformat(): {"sleep_score": 80}}, set(DAILY_ENDPOINT_ORDER)

        async def rejected_workouts(_token, _start, _end):
            raise OuraAuthError("revoked")

        monkeypatch.setattr("app.services.oura_api.ensure_valid_token", fake_token)
        monkeypatch.setattr("app.services.oura_api.fetch_oura_daily", fake_daily)
        monkeypatch.setattr("app.services.oura_api.fetch_oura_workouts", rejected_workouts)

        with pytest.raises(OuraAuthError):
            await sync_oura_from_api(db, days_back=1)
        status = (await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'oura'"))[0]["status"]
        await db.close()
        return status

    assert asyncio.run(scenario()) == "error"


@pytest.mark.parametrize("mode", ["transport", "malformed", "wrong-shape"])
def test_optional_fetch_absorbs_normalized_endpoint_failures(mode):
    class FakeClient:
        async def get(self, url, headers, params):
            request = httpx.Request("GET", url)
            if mode == "transport":
                raise httpx.ConnectError("offline", request=request)
            if mode == "malformed":
                return httpx.Response(200, text="not-json", request=request)
            return httpx.Response(200, json={"data": {}}, request=request)

    async def scenario():
        ok_endpoints = set()
        data = await _fetch_optional(FakeClient(), "daily_sleep", "token", "2026-08-01", "2026-08-02", ok_endpoints)
        return data, ok_endpoints

    data, ok_endpoints = asyncio.run(scenario())
    assert data == []
    assert ok_endpoints == set()


def test_scheduled_partial_sync_is_a_completed_job_result(monkeypatch):
    from app.services.job_handlers import handle_oura_sync
    from app.services.job_worker import JobContext

    async def fake_sync(_db, days_back):
        assert days_back == 30
        return OuraSyncResult(days=2, failed_daily_endpoints=("sleep",), workouts_synced=False)

    monkeypatch.setattr("app.services.oura_api.sync_oura_from_api", fake_sync)

    class FakeDb:
        in_transaction = False

        async def execute(self, _sql, _params):
            return None

        async def commit(self):
            return None

    result = asyncio.run(
        handle_oura_sync(
            JobContext(db=FakeDb(), user_id="user-1", job_id=1, attempt=1),
            {"days_back": 30, "trigger": "scheduled"},
        )
    )
    assert result == {
        "complete": False,
        "days": 2,
        "failed_daily_endpoints": ["sleep"],
        "workouts_synced": False,
    }


def test_sync_stores_nonzero_oura_stress_low_in_minutes(tmp_path, monkeypatch):
    """A non-zero daily_stress stress_low must land in wearable_monthly.stress_low_min.

    Oura sends seconds and the wearable columns hold minutes, summed per month
    (stress_high → stress_high_min, recovery_high → stress_rest_min).
    stress_low_min has to follow that path, not a literal 0.
    """

    async def scenario():
        import aiosqlite

        from app.migrations.runner import run_migrations
        from app.services import oura_api

        day = date.today().isoformat()
        stress_low = 5400

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def get(self, url, headers=None, params=None):
                endpoint = url.rsplit("/", 1)[-1]
                if endpoint == "daily_stress":
                    payload = [
                        {
                            "day": day,
                            "stress_high": 1200,
                            "stress_medium": 1800,
                            "stress_low": stress_low,
                            "recovery_high": 900,
                        }
                    ]
                else:
                    payload = []
                return httpx.Response(200, json={"data": payload})

        monkeypatch.setattr(oura_api.httpx, "AsyncClient", lambda **_kwargs: Client())

        async def fake_token(_db):
            return "token"

        monkeypatch.setattr(oura_api, "ensure_valid_token", fake_token)

        db = await aiosqlite.connect(tmp_path / "stress-normal.db")
        db.row_factory = aiosqlite.Row
        await run_migrations(db)
        await sync_oura_from_api(db, days_back=1)
        daily = dict((await db.execute_fetchall("SELECT * FROM wearable_daily WHERE date = ?", (day,)))[0])
        monthly = dict((await db.execute_fetchall("SELECT * FROM wearable_monthly WHERE month = ?", (day[:7],)))[0])
        await db.close()
        return daily, monthly

    daily, monthly = asyncio.run(scenario())
    assert (daily["source"], daily["stress_low_min"], daily["stress_medium_min"]) == ("oura", 90, 30)
    assert monthly["source"] == "oura"
    assert monthly["stress_high_min"] == 20
    assert monthly["stress_rest_min"] == 15
    assert monthly["stress_low_min"] == 90
