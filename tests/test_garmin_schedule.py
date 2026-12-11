"""The hourly Garmin sync and its per-account backoff, driven by a stepped clock.

The scheduler step (`scheduler._enqueue_garmin_if_due`) queues the job and the
real worker runs it through the real `garmin_sync` handler against
`FakeGarminApi`, so the backoff is recorded by the same path production takes.
`garmin_schedule.now` is the clock the backoff reads; each test moves it.
"""

import asyncio
import itertools
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote_plus

import aiosqlite
import pytest
from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

import app.services.garmin as garmin
import app.services.garmin_schedule as garmin_schedule
from app.services import job_worker, scheduler
from app.services.encryption import encrypt
from tests.helpers import user_db_path
from tests.test_garmin_sync import BUNDLE, TAB, FakeClient, FakeGarminApi, _connect_garmin, _db, _post

START = datetime(2026, 12, 9, 10, 0, 30, tzinfo=UTC)
ON_THE_HOUR = next(key for key in (f"account-{n}" for n in itertools.count()) if garmin_schedule.sync_minute(key) == 0)
GARMIN_CALLS = (
    "get_activities_by_date",
    "get_user_summary",
    "get_sleep_data",
    "get_hrv_data",
    "get_training_readiness",
    "get_training_status",
    "get_fitnessage_data",
    "get_endurance_score",
    "get_hill_score",
    "get_lactate_threshold",
    "get_cycling_ftp",
)


class Clock:
    def __init__(self, at: datetime):
        self.at = at

    def __call__(self) -> datetime:
        return self.at

    def advance(self, **delta) -> datetime:
        self.at += timedelta(**delta)
        return self.at


@pytest.fixture
def clock(monkeypatch):
    stepped = Clock(START)
    monkeypatch.setattr(garmin_schedule, "now", stepped)
    return stepped


@pytest.fixture
def api(monkeypatch):
    fake_api = FakeGarminApi()
    client = FakeClient(fake_api)
    monkeypatch.setattr(garmin, "garmin_client", lambda: client)
    return fake_api


class Account:
    """One account's database with Garmin connected, stepped through scheduler ticks."""

    def __init__(self, db, path, clock, key=ON_THE_HOUR):
        self.db = db
        self.path = path
        self.clock = clock
        self.key = key

    async def tick(self) -> list[dict]:
        """One scheduler pass at the clock's time: queue what is due, run it, return the jobs it ran."""
        before = await self._job_ids()
        await scheduler._enqueue_garmin_if_due(self.db, self.clock(), self.key)

        async def opener(_name):
            handler_db = await aiosqlite.connect(self.path)
            handler_db.row_factory = aiosqlite.Row
            return handler_db

        async def closer(handler_db):
            await handler_db.close()

        await job_worker.run_jobs_for_user(
            self.db,
            "user",
            self.path.name,
            worker_id="garmin-schedule-test",
            handler_db_opener=opener,
            handler_db_closer=closer,
        )
        rows = await self.db.execute_fetchall(
            "SELECT id, status, attempts, payload_json, last_error FROM jobs ORDER BY id"
        )
        return [dict(row) for row in rows if row["id"] not in before]

    async def _job_ids(self) -> set[int]:
        return {row["id"] for row in await self.db.execute_fetchall("SELECT id FROM jobs")}

    async def backoff(self):
        return await garmin_schedule.current_backoff(self.db, self.clock())

    async def status(self) -> str:
        rows = await self.db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'garmin'")
        return rows[0]["status"]


def _run(tmp_path, clock, scenario, name="account.db"):
    async def wrapped():
        path = tmp_path / name
        db = await _db(path)
        try:
            await _connect_garmin(db)
            return await scenario(Account(db, path, clock))
        finally:
            await db.close()

    return asyncio.run(wrapped())


def _fail_every_call(api, error) -> None:
    for name in GARMIN_CALLS:
        api.fail[name] = error


def test_a_connected_account_syncs_its_last_3_days_once_an_hour(tmp_path, clock, api):
    async def scenario(account):
        first = await account.tick()
        same_hour = await account.tick()
        clock.advance(minutes=59)
        late_in_the_hour = await account.tick()
        clock.advance(minutes=1)
        next_hour = await account.tick()
        return first, same_hour, late_in_the_hour, next_hour

    first, same_hour, late_in_the_hour, next_hour = _run(tmp_path, clock, scenario)

    assert [(job["status"], json.loads(job["payload_json"])) for job in first] == [
        ("succeeded", {"days_back": 3, "trigger": "scheduled"})
    ]
    assert same_hour == late_in_the_hour == []
    assert [job["status"] for job in next_hour] == ["succeeded"]


def test_connected_accounts_each_sync_once_an_hour_at_their_own_minute(tmp_path, clock, api):
    keys = [f"user-{n}" for n in range(8)]
    clock.at = datetime(2026, 12, 9, 10, 0, 5, tzinfo=UTC)

    async def scenario():
        accounts = []
        try:
            for key in keys:
                path = tmp_path / f"{key}.db"
                db = await _db(path)
                accounts.append(Account(db, path, clock, key))
                await _connect_garmin(db)
            started = {key: [] for key in keys}
            for _ in range(120):
                for account in accounts:
                    if await account.tick():
                        started[account.key].append((clock().hour, clock().minute))
                clock.advance(minutes=1)
            return started
        finally:
            for account in accounts:
                await account.db.close()

    started = asyncio.run(scenario())

    assert len({minute for times in started.values() for _hour, minute in times}) > 1, "every account synced at once"
    minutes = {key: garmin_schedule.sync_minute(key) for key in keys}
    assert started == {key: [(10, minute), (11, minute)] for key, minute in minutes.items()}


def test_a_scheduled_pass_queues_each_accounts_sync_at_that_accounts_own_minute(tmp_path, monkeypatch):
    users = [{"id": key, "email": f"{key}@example.com", "db_filename": f"{key}.db"} for key in ("user-0", "user-1")]
    clock = Clock(START)

    class SteppedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock()

    async def open_db(filename):
        db = await aiosqlite.connect(tmp_path / filename)
        db.row_factory = aiosqlite.Row
        return db

    async def leave_queued(*_args, **_kwargs):
        return None

    monkeypatch.setattr(scheduler, "datetime", SteppedDatetime)
    monkeypatch.setattr(scheduler, "open_user_db", open_db)
    monkeypatch.setattr(job_worker, "run_jobs_for_user", leave_queued)

    async def scenario():
        for user in users:
            db = await _db(tmp_path / user["db_filename"])
            await _connect_garmin(db)
            await db.close()
        queued_at = {}
        for _ in range(60):
            for user in users:
                await scheduler._run_scheduled_user(user, asyncio.Semaphore(1))
                with sqlite3.connect(tmp_path / user["db_filename"]) as db:
                    if db.execute("SELECT 1 FROM jobs WHERE kind = 'garmin_sync'").fetchone():
                        queued_at.setdefault(user["id"], clock().minute)
            clock.advance(minutes=1)
        return queued_at

    minutes = {user["id"]: garmin_schedule.sync_minute(user["id"]) for user in users}
    assert len(set(minutes.values())) == 2, "the two accounts must differ for the pass to show a spread"
    assert asyncio.run(scenario()) == minutes


def test_a_pass_ten_minutes_before_the_hour_ends_still_syncs_the_latest_account(tmp_path, clock, api):
    latest = max((f"user-{n}" for n in range(500)), key=garmin_schedule.sync_minute)
    clock.at = datetime(2026, 12, 9, 10, 50, 0, tzinfo=UTC)

    async def scenario():
        path = tmp_path / "latest.db"
        db = await _db(path)
        try:
            await _connect_garmin(db)
            return await Account(db, path, clock, latest).tick()
        finally:
            await db.close()

    assert [job["status"] for job in asyncio.run(scenario())] == ["succeeded"]


def test_every_sync_minute_falls_in_the_first_50_minutes_of_the_hour():
    minutes = {garmin_schedule.sync_minute(f"user-{number}") for number in range(500)}

    assert max(minutes) <= 49
    assert max(minutes) >= 45, "the spread no longer uses the first 50 minutes"


def test_an_accounts_sync_minute_is_the_same_in_every_process():
    def minute_in_a_new_process(seed: str) -> str:
        code = "from app.services.garmin_schedule import sync_minute; print(sync_minute('user-1'))"
        env = {**os.environ, "PYTHONHASHSEED": seed}
        return subprocess.run(  # noqa: S603
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
        ).stdout.strip()

    assert minute_in_a_new_process("1") == minute_in_a_new_process("2") == str(garmin_schedule.sync_minute("user-1"))


@pytest.mark.parametrize(
    "error",
    [GarminConnectTooManyRequestsError("429"), GarminConnectConnectionError("connection reset")],
    ids=["throttle", "transport"],
)
def test_failures_back_off_longer_each_time_up_to_the_cap_then_a_success_ends_it(tmp_path, clock, api, error):
    _fail_every_call(api, error)

    async def scenario(account):
        waits = []
        for _ in range(6):
            failed_at = clock()
            jobs = await account.tick()
            assert [(job["status"], job["attempts"]) for job in jobs] == [("failed", 1)], "no quick job retry"
            assert "hourly sync waits until" in jobs[0]["last_error"]
            backoff = await account.backoff()
            wait = backoff.retry_at - failed_at
            waits.append(wait)
            clock.advance(seconds=wait.total_seconds() - 60)
            assert await account.tick() == [], "nothing is queued while the account backs off"
            clock.advance(seconds=90)
        api.fail.clear()
        recovered = await account.tick()
        after_recovery = await account.backoff()
        clock.advance(hours=1)
        next_hour = await account.tick()
        return waits, recovered, after_recovery, next_hour

    waits, recovered, after_recovery, next_hour = _run(tmp_path, clock, scenario)

    assert [wait / timedelta(hours=1) for wait in waits] == [2, 4, 8, 16, 24, 24]
    assert [job["status"] for job in recovered] == ["succeeded"]
    assert after_recovery is None
    assert [job["status"] for job in next_hour] == ["succeeded"], "a success puts the account back on the hour"


def test_a_success_resets_the_wait_to_its_first_step(tmp_path, clock, api):
    async def scenario(account):
        _fail_every_call(api, GarminConnectTooManyRequestsError("429"))
        await account.tick()
        clock.at = (await account.backoff()).retry_at + timedelta(seconds=30)
        await account.tick()
        clock.at = (await account.backoff()).retry_at + timedelta(seconds=30)
        api.fail.clear()
        await account.tick()
        clock.advance(hours=1)
        _fail_every_call(api, GarminConnectTooManyRequestsError("429"))
        failed_at = clock()
        await account.tick()
        return (await account.backoff()).retry_at - failed_at

    assert _run(tmp_path, clock, scenario) == timedelta(hours=2)


def test_a_refused_token_stops_the_schedule_until_the_account_connects_again(tmp_path, clock, api):
    async def scenario(account):
        api.fail["get_activities_by_date"] = GarminConnectAuthenticationError("401 Unauthorized")
        refused = await account.tick()
        status = await account.status()
        calls = len(api.calls)
        later = []
        for _ in range(48):
            clock.advance(hours=1)
            later += await account.tick()
        calls_while_stopped = len(api.calls) - calls
        api.fail.clear()
        await garmin._store_tokens(account.db, BUNDLE)
        reconnected = await account.tick()
        return refused, status, later, calls_while_stopped, reconnected

    refused, status, later, calls_while_stopped, reconnected = _run(tmp_path, clock, scenario)

    assert [(job["status"], job["attempts"]) for job in refused] == [("failed", 1)]
    assert "Connect it again" in refused[0]["last_error"]
    assert status == "error"
    assert later == [] and calls_while_stopped == 0, "a refused token queues nothing and calls Garmin no more"
    assert [job["status"] for job in reconnected] == ["succeeded"]


def test_connecting_again_ends_the_backoff(tmp_path, clock, api):
    async def scenario(account):
        _fail_every_call(api, GarminConnectTooManyRequestsError("429"))
        await account.tick()
        api.fail.clear()
        clock.advance(hours=1)
        waiting = await account.tick()
        await garmin._store_tokens(account.db, BUNDLE)
        return waiting, await account.backoff(), await account.tick()

    waiting, backoff, reconnected = _run(tmp_path, clock, scenario)

    assert waiting == []
    assert backoff is None
    assert [job["status"] for job in reconnected] == ["succeeded"]


def test_one_account_backing_off_leaves_another_on_its_hourly_sync(tmp_path, clock, api):
    async def throttled(account):
        _fail_every_call(api, GarminConnectTooManyRequestsError("429"))
        await account.tick()
        api.fail.clear()
        return await account.backoff()

    async def healthy(account):
        return await account.tick()

    backoff = _run(tmp_path, clock, throttled, name="throttled.db")
    clock.advance(hours=1)
    jobs = _run(tmp_path, clock, healthy, name="healthy.db")

    assert backoff is not None and backoff.retry_at > clock()
    assert [job["status"] for job in jobs] == ["succeeded"]


def test_the_scheduler_pass_queues_the_hourly_garmin_sync_unless_the_account_backs_off(tmp_path):
    async def garmin_jobs(db) -> int:
        rows = await db.execute_fetchall("SELECT COUNT(*) AS n FROM jobs WHERE kind = 'garmin_sync'")
        return rows[0]["n"]

    async def scenario():
        db = await _db(tmp_path / "scheduled.db")
        try:
            await _connect_garmin(db)
            await scheduler._enqueue_due_jobs(db, ON_THE_HOUR)
            queued = await garmin_jobs(db)
            await db.execute("DELETE FROM jobs")
            await db.executemany(
                "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                [
                    (garmin_schedule.FAILURES_SETTING, "1"),
                    (garmin_schedule.RETRY_AT_SETTING, (datetime.now(UTC) + timedelta(hours=2)).isoformat()),
                ],
            )
            await db.commit()
            await scheduler._enqueue_due_jobs(db, ON_THE_HOUR)
            return queued, await garmin_jobs(db)
        finally:
            await db.close()

    queued, while_backing_off = asyncio.run(scenario())

    assert queued == 1
    assert while_backing_off == 0


def test_disconnecting_ends_the_backoff(tmp_path, clock, api):
    async def scenario(account):
        _fail_every_call(api, GarminConnectTooManyRequestsError("429"))
        await account.tick()
        backing_off = await account.backoff()
        await garmin.disconnect(account.db, "user")
        keys = await account.db.execute_fetchall(
            "SELECT key FROM app_settings WHERE key IN (?, ?)",
            (garmin_schedule.FAILURES_SETTING, garmin_schedule.RETRY_AT_SETTING),
        )
        return backing_off, await account.backoff(), keys

    backing_off, after_disconnect, keys = _run(tmp_path, clock, scenario)

    assert backing_off is not None
    assert after_disconnect is None
    assert keys == []


def _backing_off_account(retry_at: datetime) -> None:
    with sqlite3.connect(user_db_path()) as db:
        db.execute("DELETE FROM jobs")
        db.execute("DELETE FROM integrations WHERE provider = 'garmin'")
        db.execute(
            "INSERT INTO integrations (provider, client_id, client_secret_enc, access_token_enc, status) "
            "VALUES ('garmin', '', '', ?, 'connected')",
            (encrypt(BUNDLE),),
        )
        db.executemany(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
            [(garmin_schedule.FAILURES_SETTING, "2"), (garmin_schedule.RETRY_AT_SETTING, retry_at.isoformat())],
        )
        db.commit()


@pytest.fixture
def garmin_account(auth_client):
    yield
    with sqlite3.connect(user_db_path()) as db:
        db.execute("DELETE FROM jobs")
        db.execute("DELETE FROM integrations WHERE provider = 'garmin'")
        db.execute(
            "DELETE FROM app_settings WHERE key IN (?, ?)",
            (garmin_schedule.FAILURES_SETTING, garmin_schedule.RETRY_AT_SETTING),
        )
        db.commit()


def test_the_card_and_sync_now_say_the_account_is_backing_off(auth_client, garmin_account):
    retry_at = datetime.now(UTC) + timedelta(hours=3)
    _backing_off_account(retry_at)
    when = retry_at.astimezone().strftime("%Y-%m-%d %H:%M %Z")

    card = auth_client.get(TAB).text
    response = _post(auth_client, "/settings/garmin/sync", {"job_nonce": "c" * 32})
    after_sync_now = auth_client.get(response.headers["location"]).text

    assert "Backing off" in card
    assert f"the hourly sync is backing off until {when}" in card
    assert 'action="/settings/garmin/sync"' in card, "Sync now stays available while the account backs off"
    assert f"the hourly sync is backing off until {when}" in after_sync_now
    with sqlite3.connect(user_db_path()) as db:
        assert db.execute("SELECT COUNT(*) FROM jobs WHERE kind = 'garmin_sync'").fetchone()[0] == 1


@pytest.fixture
def warsaw_time(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Warsaw")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_the_card_shows_last_synced_and_the_retry_in_one_labelled_zone(auth_client, garmin_account, warsaw_time):
    _backing_off_account(datetime(2099, 1, 5, 12, 8, tzinfo=UTC))
    with sqlite3.connect(user_db_path()) as db:
        db.execute("UPDATE integrations SET last_sync_at = '2026-12-09T10:08:00+00:00' WHERE provider = 'garmin'")
        db.commit()

    card = auth_client.get(TAB).text

    assert "Last synced 2026-12-09 11:08 CET." in card
    assert "backing off until 2099-01-05 13:08 CET." in card


def test_the_wearables_page_says_the_account_is_backing_off_beside_sync_garmin(auth_client, garmin_account):
    retry_at = datetime.now(UTC) + timedelta(hours=3)
    _backing_off_account(retry_at)
    when = retry_at.astimezone().strftime("%Y-%m-%d %H:%M %Z")

    views = {source: auth_client.get(f"/wearables?source={source}").text for source in ("all", "garmin", "oura")}

    for source in ("all", "garmin"):
        page = views[source]
        assert f"the hourly sync is backing off until {when}." in page, source
        assert page.index("Sync Garmin") < page.index("data-garmin-backoff") < page.index('id="metric-content"')
    assert "data-garmin-backoff" not in views["oura"], "the Oura view has no Sync Garmin to explain"


def test_the_wearables_page_says_nothing_once_the_wait_is_over(auth_client, garmin_account):
    _backing_off_account(datetime.now(UTC) - timedelta(minutes=1))

    page = auth_client.get("/wearables?source=garmin").text

    assert "Sync Garmin" in page
    assert "data-garmin-backoff" not in page


def test_the_card_drops_the_backoff_once_its_wait_is_over(auth_client, garmin_account):
    _backing_off_account(datetime.now(UTC) - timedelta(minutes=1))

    card = auth_client.get(TAB).text
    response = _post(auth_client, "/settings/garmin/sync", {"job_nonce": "d" * 32})

    assert "Backing off" not in card and "data-garmin-backoff" not in card
    assert "backing" not in unquote_plus(response.headers["location"])
