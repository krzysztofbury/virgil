"""The main device's workouts in the training log, and reading them over REST and MCP (#362, ADR 0049).

Garmin is the `FakeGarminApi` of test_garmin_sync, so the sync tests run the
real adapter and sync. The rule tests seed `wearable_workouts` the way a sync
writes it and run the feed every sync ends with. Edits and deletes go through
the real REST and web paths, on the account database those paths use.
"""

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import aiosqlite
import pytest

from app.services import device_training
from app.services.device_training import feed_training_log
from app.services.garmin_sync import sync_garmin
from mcp_server import virgil_mcp
from tests.helpers import csrf_token, user_db_path
from tests.test_api_wearables import _tool_result
from tests.test_garmin_sync import TODAY, _activity, _connect_garmin
from tests.test_garmin_sync import api as api  # noqa: F401 - the FakeGarminApi fixture

KEY = {"X-API-Key": "test-key-123"}
D = (date.today() - timedelta(days=2)).isoformat()


async def _open(path) -> aiosqlite.Connection:
    from app.migrations.runner import run_migrations

    db = await aiosqlite.connect(path)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA foreign_keys=ON")
    await run_migrations(db)
    return db


def _feed(path) -> bool:
    async def run():
        db = await _open(path)
        try:
            return await feed_training_log(db)
        finally:
            await db.close()

    return asyncio.run(run())


def _sql(path, statement: str, params=()) -> int:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        cursor = conn.execute(statement, params)
        conn.commit()
        return cursor.lastrowid


def _rows(path, statement: str, params=()) -> list[dict]:
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(statement, params)]


def _workout(path, source_id: str, activity: str, *, day: str = D, start: str = "07:00", source="garmin", **values):
    columns = {"duration_minutes": 50, "distance_meters": None, "perceived_effort": None, **values}
    names = ", ".join(columns)
    marks = ", ".join("?" for _ in columns)
    _sql(
        path,
        f"INSERT INTO wearable_workouts (source, source_id, date, activity, start_datetime, {names}) "  # noqa: S608
        f"VALUES (?, ?, ?, ?, ?, {marks})",
        (source, source_id, day, activity, f"{day}T{start}:00", *columns.values()),
    )


def _exercise(path) -> int:
    _sql(path, "INSERT OR IGNORE INTO training_exercises (name, section) VALUES ('Air Squat', 'Core')")
    return _rows(path, "SELECT id FROM training_exercises WHERE name = 'Air Squat' COLLATE NOCASE")[0]["id"]


def _session_of(path, source_id: str) -> int:
    return _rows(path, "SELECT session_id FROM training_device_links WHERE source_id = ?", (source_id,))[0][
        "session_id"
    ]


def _hand_session(path, day: str = D, notes: str = "5x5 back squat") -> int:
    session_id = _sql(
        path, "INSERT INTO training_sessions (date, duration_minutes, notes) VALUES (?, 60, ?)", (day, notes)
    )
    exercise_id = _exercise(path)
    for set_number in (1, 2):
        _sql(
            path,
            "INSERT INTO training_entries (session_id, exercise_id, set_number, reps, weight) VALUES (?, ?, ?, 5, 80)",
            (session_id, exercise_id, set_number),
        )
    return session_id


async def _vocabulary(db) -> tuple[int, int]:
    rows = await db.execute_fetchall(
        "SELECT (SELECT COUNT(*) FROM exercise_library), (SELECT COUNT(*) FROM training_exercises)"
    )
    return tuple(rows[0])


def _primary(path, source: str) -> None:
    _sql(path, "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('wearable_primary_source', ?)", (source,))


def _log(path) -> list[dict]:
    """Every session with its device link, the way a reader of the log would see it."""
    return _rows(
        path,
        "SELECT s.id, s.date, s.duration_minutes, s.notes, l.source, l.source_id, l.origin, l.activity, "
        "l.perceived_effort, (SELECT COUNT(*) FROM training_entries e WHERE e.session_id = s.id) AS sets "
        "FROM training_sessions s LEFT JOIN training_device_links l ON l.session_id = s.id ORDER BY s.id",
    )


def _dump(path) -> dict:
    return {
        table: _rows(path, f"SELECT * FROM {table} ORDER BY id")  # noqa: S608
        for table in ("training_sessions", "training_entries", "training_device_links", "training_exercises")
    }


@pytest.fixture
def account(tmp_path):
    path = tmp_path / "account.db"

    async def create():
        await (await _open(path)).close()

    asyncio.run(create())
    _primary(path, "garmin")
    return path


def test_a_synced_garmin_swim_reaches_the_log_with_its_device_data(tmp_path, api):
    api.add_day(TODAY.isoformat())
    swim = _activity(7001, f"{TODAY} 06:30:00", type_key="lap_swimming", seconds=2400.0)
    api.activities = [swim]
    path = tmp_path / "garmin.db"

    async def scenario():
        db = await _open(path)
        try:
            await _connect_garmin(db)
            await db.execute("INSERT INTO app_settings (key, value) VALUES ('wearable_primary_source', 'garmin')")
            await db.commit()
            vocabulary = await _vocabulary(db)
            await sync_garmin(db, 1, today=TODAY)
            return vocabulary, await _vocabulary(db)
        finally:
            await db.close()

    vocabulary_before, vocabulary_after = asyncio.run(scenario())

    (session,) = _rows(path, "SELECT id, date, duration_minutes, notes FROM training_sessions")
    assert (session["date"], session["duration_minutes"], session["notes"]) == (TODAY.isoformat(), 40, "")
    (link,) = _rows(path, "SELECT * FROM training_device_links")
    assert (link["session_id"], link["source"], link["source_id"], link["origin"]) == (
        session["id"],
        "garmin",
        "7001",
        "imported",
    )
    assert link["activity"] == "lap_swimming"
    assert (link["distance_meters"], link["calories"], link["avg_hr"], link["max_hr"]) == (7520.5, 455.0, 148.0, 171.0)
    assert (link["aerobic_effect"], link["anaerobic_effect"], link["perceived_effort"], link["feel"]) == (
        3.4,
        1.2,
        7,
        4,
    )
    assert _rows(path, "SELECT COUNT(*) AS n FROM training_entries") == [{"n": 0}], "no sets are invented"
    assert vocabulary_after == vocabulary_before, "no movement is added to the library or the training plan"


def test_an_oura_sync_feeds_the_log_when_oura_is_the_main_device(account, monkeypatch):
    from app.services import oura_api

    _primary(account, "oura")

    async def token(_db):
        return "token"

    async def daily(_token, _start, _end):
        return {D: {"sleep_score": 80}}, {"daily_sleep"}

    async def workouts(_token, _start, _end):
        return [
            {
                "oura_id": "oura-run-1",
                "date": D,
                "activity": "running",
                "duration_minutes": 31,
                "calories": 300.0,
                "distance_meters": 5100.0,
                "intensity": "moderate",
                "start_datetime": f"{D}T18:00:00",
                "end_datetime": f"{D}T18:31:00",
            }
        ]

    monkeypatch.setattr(oura_api, "ensure_valid_token", token)
    monkeypatch.setattr(oura_api, "fetch_oura_daily", daily)
    monkeypatch.setattr(oura_api, "fetch_oura_workouts", workouts)

    async def sync():
        db = await _open(account)
        try:
            await oura_api.sync_oura_from_api(db, days_back=3)
        finally:
            await db.close()

    asyncio.run(sync())

    assert [(row["date"], row["duration_minutes"], row["source"], row["origin"]) for row in _log(account)] == [
        (D, 31, "oura", "imported")
    ]


def test_a_same_kind_workout_joins_the_hand_logged_session_and_another_kind_gets_its_own(account):
    hand = _hand_session(account)
    _workout(account, "g-strength", "strength_training", start="09:00", duration_minutes=55)
    _workout(account, "g-run", "running", start="17:00", duration_minutes=30)

    assert _feed(account) is True

    assert _log(account) == [
        {
            "id": hand,
            "date": D,
            "duration_minutes": 60,
            "notes": "5x5 back squat",
            "source": "garmin",
            "source_id": "g-strength",
            "origin": "linked",
            "activity": "strength_training",
            "perceived_effort": None,
            "sets": 2,
        },
        {
            "id": hand + 1,
            "date": D,
            "duration_minutes": 30,
            "notes": "",
            "source": "garmin",
            "source_id": "g-run",
            "origin": "imported",
            "activity": "running",
            "perceived_effort": None,
            "sets": 0,
        },
    ]


def test_two_gym_workouts_and_one_hand_session_pair_the_earliest_start_and_import_the_other(account):
    hand = _hand_session(account)
    _workout(account, "g-late", "hiit", start="18:00")
    _workout(account, "g-early", "strength_training", start="06:00")

    _feed(account)

    assert [(row["id"] == hand, row["source_id"], row["origin"]) for row in _log(account)] == [
        (True, "g-early", "linked"),
        (False, "g-late", "imported"),
    ]


def test_one_gym_workout_joins_the_first_of_two_hand_sessions(account):
    first = _hand_session(account, notes="first")
    second = _hand_session(account, notes="second")
    _workout(account, "g-strength", "strength_training")

    _feed(account)

    assert [(row["id"], row["source_id"]) for row in _log(account)] == [(first, "g-strength"), (second, None)]


def test_a_hand_session_logged_after_the_import_takes_over_the_untouched_gym_import(account):
    _workout(account, "g-strength", "strength_training")
    _feed(account)
    hand = _hand_session(account)

    _feed(account)

    assert [(row["id"], row["source_id"], row["origin"], row["sets"]) for row in _log(account)] == [
        (hand, "g-strength", "linked", 2)
    ]


def _arm_manual_sets(client, session_id):
    token = csrf_token(client, "/training")
    assert client.post(f"/training/session/{session_id}/manual", data={"_csrf_token": token}).status_code == 200


def _add_a_set_without_the_edit_mark(_client, session_id):
    _with_one_set(session_id)


@pytest.mark.parametrize(
    "start", [_arm_manual_sets, _add_a_set_without_the_edit_mark], ids=["manual-entry-armed", "has-sets"]
)
def test_a_hand_session_logged_later_leaves_an_import_the_user_started_on_alone(auth_client, start):
    path = user_db_path()
    _primary(path, "garmin")
    _workout(path, "g-gym", "strength_training")
    _feed(path)
    imported = _session_of(path, "g-gym")
    start(auth_client, imported)
    before = _dump(path)
    hand = _hand_session(path, notes="logged later")

    assert _feed(path) is True

    after = _dump(path)
    assert [(row["id"], row["source_id"], row["origin"]) for row in _log(path)] == [
        (imported, "g-gym", "imported"),
        (hand, None, None),
    ]
    assert after["training_sessions"][0] == before["training_sessions"][0], "the pending parse or sets survive"
    assert after["training_device_links"] == before["training_device_links"]


def test_a_hand_session_logged_later_leaves_a_linked_session_the_user_wrote_alone(account):
    written = _sql(account, "INSERT INTO training_sessions (date, notes) VALUES (?, 'easy mobility day')", (D,))
    _workout(account, "g-gym", "strength_training")
    _feed(account)
    before = _dump(account)
    hand = _hand_session(account, notes="logged later")

    assert _feed(account) is True

    assert [(row["id"], row["notes"], row["source_id"], row["origin"]) for row in _log(account)] == [
        (written, "easy mobility day", "g-gym", "linked"),
        (hand, "logged later", None, None),
    ]
    assert _dump(account)["training_device_links"] == before["training_device_links"]


@pytest.mark.parametrize("activity", ["running", "lap_swimming"])
def test_a_hand_session_logged_later_leaves_an_untouched_import_of_another_kind_alone(account, activity):
    _workout(account, "g-cardio", activity)
    _feed(account)
    imported = _session_of(account, "g-cardio")
    before = _dump(account)
    hand = _hand_session(account, notes="logged later")

    assert _feed(account) is True

    assert [(row["id"], row["source_id"], row["origin"], row["sets"]) for row in _log(account)] == [
        (imported, "g-cardio", "imported", 0),
        (hand, None, None, 2),
    ]
    assert _dump(account)["training_device_links"] == before["training_device_links"]


def test_a_workout_dated_after_today_waits_for_its_date(account, monkeypatch):
    tomorrow = date.today() + timedelta(days=1)
    _workout(account, "g-tomorrow", "running", day=tomorrow.isoformat())

    _feed(account)

    assert _log(account) == []
    assert _rows(account, "SELECT COUNT(*) AS n FROM training_device_links") == [{"n": 0}]

    class Tomorrow(date):
        @classmethod
        def today(cls):
            return tomorrow

    monkeypatch.setattr(device_training, "date", Tomorrow)
    _feed(account)

    assert [(row["date"], row["source_id"], row["origin"]) for row in _log(account)] == [
        (tomorrow.isoformat(), "g-tomorrow", "imported")
    ]


@pytest.mark.parametrize(
    ("device_minutes", "session_minutes"), [(0, None), (1, 1), (1440, 1440), (1441, 1440), (2000, 1440)]
)
def test_an_imports_duration_is_left_empty_without_one_and_capped_at_a_day(account, device_minutes, session_minutes):
    _workout(account, "g-swim", "lap_swimming", duration_minutes=device_minutes)

    _feed(account)

    assert [(row["source_id"], row["duration_minutes"]) for row in _log(account)] == [("g-swim", session_minutes)]


def test_an_untouched_import_follows_the_device(account):
    _workout(account, "g-swim", "lap_swimming", duration_minutes=40)
    _feed(account)

    _sql(account, "UPDATE wearable_workouts SET perceived_effort = 6, duration_minutes = 42 WHERE source_id = 'g-swim'")
    _feed(account)

    ((duration, effort),) = [(row["duration_minutes"], row["perceived_effort"]) for row in _log(account)]
    assert (duration, effort) == (42, 6)


def test_rerunning_the_feed_changes_nothing(account):
    _hand_session(account)
    _workout(account, "g-strength", "strength_training")
    _workout(account, "g-old", "cycling", day=(date.today() - timedelta(days=400)).isoformat())
    _feed(account)
    first = _dump(account)

    _feed(account)

    assert _dump(account) == first
    assert len(first["training_device_links"]) == 2, "the backfill reaches workouts older than any sync window"


def _api_patch(client, session_id, payload):
    response = client.patch(f"/api/training/sessions/{session_id}", headers=KEY, json=payload)
    assert response.status_code == 200, response.text


def _web_set_edit(client, session_id):
    path = user_db_path()
    (entry,) = _rows(path, "SELECT id FROM training_entries WHERE session_id = ? LIMIT 1", (session_id,))
    token = csrf_token(client, "/training")
    data = {"movement": "Air Squat", "set_number": "1", "reps": "8", "weight": "60", "_csrf_token": token}
    assert client.post(f"/training/entry/{entry['id']}/edit", data=data).status_code == 200


def _web_set_delete(client, session_id):
    (entry,) = _rows(user_db_path(), "SELECT id FROM training_entries WHERE session_id = ? LIMIT 1", (session_id,))
    token = csrf_token(client, "/training")
    assert client.post(f"/training/entry/{entry['id']}/delete", data={"_csrf_token": token}).status_code == 200


def _web_manual_sets(client, session_id):
    token = csrf_token(client, "/training")
    assert client.post(f"/training/session/{session_id}/manual", data={"_csrf_token": token}).status_code == 200
    data = {
        "session_id": str(session_id),
        "entry_count": "1",
        "entry_0_movement": "Air Squat",
        "entry_0_set_number": "1",
        "entry_0_reps": "20",
        "_csrf_token": csrf_token(client, f"/training/wod/confirm/{session_id}"),
    }
    assert client.post("/training/wod/confirm", data=data).status_code == 200


def _with_one_set(session_id):
    path = user_db_path()
    exercise_id = _exercise(path)
    _sql(
        path,
        "INSERT INTO training_entries (session_id, exercise_id, set_number, reps) VALUES (?, ?, 1, 10)",
        (session_id, exercise_id),
    )


EDITS = {
    "api-duration": (False, lambda client, sid: _api_patch(client, sid, {"duration_minutes": 35})),
    "api-notes": (False, lambda client, sid: _api_patch(client, sid, {"notes": "felt slow"})),
    "api-sets": (False, lambda client, sid: _api_patch(client, sid, {"entries": [{"movement": "Air Squat"}]})),
    "web-manual-sets": (False, _web_manual_sets),
    "web-set-edit": (True, _web_set_edit),
    "web-set-delete": (True, _web_set_delete),
}


@pytest.mark.parametrize("edit", list(EDITS))
def test_after_the_user_edits_an_import_no_sync_changes_it(auth_client, edit):
    path = user_db_path()
    _primary(path, "garmin")
    _workout(path, "g-gym", "strength_training", duration_minutes=40)
    _feed(path)
    ((session_id,),) = [(row["id"],) for row in _log(path)]
    needs_a_set, apply = EDITS[edit]
    if needs_a_set:
        _with_one_set(session_id)
    apply(auth_client, session_id)
    edited = _dump(path)

    _sql(path, "UPDATE wearable_workouts SET duration_minutes = 90, perceived_effort = 9 WHERE source_id = 'g-gym'")
    _hand_session(path)
    _feed(path)

    after = _dump(path)
    assert after["training_sessions"][0] == edited["training_sessions"][0]
    assert after["training_device_links"] == edited["training_device_links"], "the device data is frozen too"


def test_after_the_user_edits_a_linked_session_its_device_data_stops_following(auth_client):
    path = user_db_path()
    _primary(path, "garmin")
    hand = _hand_session(path)
    _workout(path, "g-gym", "strength_training", perceived_effort=5)
    _feed(path)

    _api_patch(auth_client, hand, {"notes": "corrected"})
    _sql(path, "UPDATE wearable_workouts SET perceived_effort = 9 WHERE source_id = 'g-gym'")
    _feed(path)

    assert [(row["notes"], row["perceived_effort"], row["sets"]) for row in _log(path)] == [("corrected", 5, 2)]


def _api_delete(client, session_id):
    assert client.delete(f"/api/training/sessions/{session_id}", headers=KEY).status_code == 200


def _web_delete(client, session_id):
    token = csrf_token(client, "/training")
    assert client.post(f"/training/session/{session_id}/delete", data={"_csrf_token": token}).status_code == 200


@pytest.mark.parametrize("delete", [_api_delete, _web_delete], ids=["api", "web"])
@pytest.mark.parametrize("activity", ["lap_swimming", "strength_training"], ids=["imported", "linked"])
def test_a_deleted_device_session_is_not_recreated(auth_client, delete, activity):
    path = user_db_path()
    _primary(path, "garmin")
    if activity == "strength_training":
        _hand_session(path)
    _workout(path, "g-1", activity)
    _feed(path)
    ((session_id,),) = [(row["id"],) for row in _log(path)]

    delete(auth_client, session_id)

    assert (_feed(path), _feed(path)) == (True, True)

    assert _log(path) == []
    assert _rows(path, "SELECT source_id, session_id FROM training_device_links") == [
        {"source_id": "g-1", "session_id": None}
    ]


def test_a_session_deleted_without_foreign_keys_is_not_recreated_either(account):
    _workout(account, "g-1", "running")
    _feed(account)
    with closing(sqlite3.connect(account)) as conn:
        conn.execute("DELETE FROM training_sessions")
        conn.commit()

    assert _feed(account) is True

    assert _log(account) == []


def test_the_90_day_backfill_does_not_recreate_a_deleted_import(tmp_path, api):
    day = (TODAY - timedelta(days=30)).isoformat()
    api.activities = [_activity(7101, f"{day} 06:30:00")]
    api.add_day(TODAY.isoformat())
    path = tmp_path / "garmin.db"

    async def scenario():
        db = await _open(path)
        try:
            await _connect_garmin(db)
            await db.execute("INSERT INTO app_settings (key, value) VALUES ('wearable_primary_source', 'garmin')")
            await db.commit()
            await sync_garmin(db, 90, today=TODAY)
            await db.execute("DELETE FROM training_sessions")
            await db.commit()
            await sync_garmin(db, 90, today=TODAY)
        finally:
            await db.close()

    asyncio.run(scenario())

    assert _rows(path, "SELECT COUNT(*) AS n FROM training_sessions") == [{"n": 0}]
    assert _rows(path, "SELECT source_id, session_id FROM training_device_links") == [
        {"source_id": "7101", "session_id": None}
    ]


@pytest.mark.parametrize(("primary", "imported"), [(None, ["o-1"]), ("oura", ["o-1"]), ("garmin", ["g-1"])])
def test_only_the_main_devices_workouts_reach_the_log(account, primary, imported):
    _sql(account, "DELETE FROM app_settings WHERE key = 'wearable_primary_source'")
    if primary:
        _primary(account, primary)
    _workout(account, "o-1", "running", source="oura")
    _workout(account, "g-1", "running", start="08:00")

    _feed(account)

    assert [row["source_id"] for row in _log(account)] == imported


def test_switching_the_main_device_keeps_what_was_imported_and_does_not_log_a_day_twice(account):
    _primary(account, "oura")
    _workout(account, "o-run", "running", source="oura", duration_minutes=30)
    _feed(account)
    before = _log(account)

    _primary(account, "garmin")
    _workout(account, "g-run", "running", duration_minutes=31)
    other_day = (date.fromisoformat(D) - timedelta(days=1)).isoformat()
    _workout(account, "g-ride", "cycling", day=other_day)
    _sql(account, "UPDATE wearable_workouts SET duration_minutes = 99 WHERE source_id = 'o-run'")
    _feed(account)

    after = _log(account)
    assert after[0] == before[0], "the Oura session is neither rewritten nor removed"
    assert [row["source_id"] for row in after] == ["o-run", "g-ride"], "D already holds the Oura run"


def test_a_failing_feed_leaves_the_garmin_sync_whole_and_the_next_sync_catches_up(tmp_path, api, monkeypatch):
    api.add_day(TODAY.isoformat())
    api.activities = [_activity(7201, f"{TODAY} 06:30:00")]
    path = tmp_path / "garmin.db"

    async def broken(db):
        await db.execute("BEGIN IMMEDIATE")
        await db.execute("INSERT INTO training_sessions (date, notes) VALUES ('2026-01-01', 'half-written')")
        raise sqlite3.OperationalError("database disk image is malformed")

    async def scenario():
        db = await _open(path)
        try:
            await _connect_garmin(db)
            await db.execute("INSERT INTO app_settings (key, value) VALUES ('wearable_primary_source', 'garmin')")
            await db.commit()
            with monkeypatch.context() as patch:
                patch.setattr(device_training, "_feed", broken)
                result = await sync_garmin(db, 1, today=TODAY)
            workouts = await db.execute_fetchall("SELECT source_id FROM wearable_workouts")
            sessions_after_failure = await db.execute_fetchall("SELECT COUNT(*) AS n FROM training_sessions")
            await sync_garmin(db, 1, today=TODAY)
            return result, [row[0] for row in workouts], sessions_after_failure[0]["n"]
        finally:
            await db.close()

    result, workouts, sessions_after_failure = asyncio.run(scenario())

    assert result.complete and result.days == 1
    assert workouts == ["7201"]
    assert sessions_after_failure == 0, "the half-written log change was rolled back"
    assert [row["source_id"] for row in _log(path)] == ["7201"]


@pytest.fixture
def synced(auth_client):
    path = user_db_path()
    _primary(path, "garmin")
    hand = _hand_session(path)
    _workout(path, "g-gym", "strength_training", start="09:00", perceived_effort=7, distance_meters=None)
    _workout(path, "g-swim", "lap_swimming", start="12:00", distance_meters=1500.0, duration_minutes=40)
    _workout(path, "o-walk", "walking", source="oura", start="15:00")
    _workout(path, "g-old", "running", day=(date.today() - timedelta(days=30)).isoformat())
    _feed(path)
    return auth_client, hand


def test_the_workouts_read_returns_a_range_and_names_each_ones_session(synced):
    client, hand = synced

    response = client.get("/api/wearables/workouts", headers=KEY, params={"start": D, "end": D})

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["start"], body["end"], body["source"]) == (D, D, None)
    assert [(w["source"], w["source_id"], w["activity"]) for w in body["workouts"]] == [
        ("garmin", "g-gym", "strength_training"),
        ("garmin", "g-swim", "lap_swimming"),
        ("oura", "o-walk", "walking"),
    ]
    gym, swim, walk = body["workouts"]
    assert gym["training_session_id"] == hand
    assert swim["training_session_id"] not in (None, hand)
    assert walk["training_session_id"] is None, "Oura is not the main device"
    assert (swim["distance_meters"], swim["duration_minutes"], gym["perceived_effort"]) == (1500.0, 40, 7)
    assert "id" not in swim and "created_at" not in swim


def test_the_workouts_read_filters_by_device_and_defaults_to_the_last_week(synced):
    client, _hand = synced

    oura = client.get("/api/wearables/workouts", headers=KEY, params={"source": "oura"}).json()
    default = client.get("/api/wearables/workouts", headers=KEY).json()

    assert [w["source_id"] for w in oura["workouts"]] == ["o-walk"]
    assert default["start"] == (date.today() - timedelta(days=6)).isoformat()
    assert [w["source_id"] for w in default["workouts"]] == ["g-gym", "g-swim", "o-walk"]


@pytest.mark.parametrize(
    "params",
    [
        {"source": "fitbit"},
        {"start": "2026-02-30"},
        {"start": D, "end": "2020-01-01"},
        {"start": "2024-01-01", "end": "2025-01-01"},
    ],
    ids=["unknown-device", "bad-date", "start-after-end", "over-366-days"],
)
def test_the_workouts_read_refuses_a_bad_range_or_device(synced, params):
    client, _hand = synced
    assert client.get("/api/wearables/workouts", headers=KEY, params=params).status_code == 422


def test_the_workouts_read_accepts_the_longest_range_of_366_days_both_ends_included(synced):
    client, _hand = synced

    response = client.get("/api/wearables/workouts", headers=KEY, params={"start": "2024-01-01", "end": "2024-12-31"})

    assert response.status_code == 200, response.text
    assert (response.json()["start"], response.json()["end"]) == ("2024-01-01", "2024-12-31")


def test_the_training_reads_show_each_sessions_device_origin(synced):
    client, hand = synced

    summary = client.get("/api/training", headers=KEY, params={"range": 7}).json()["sessions"]
    detail = client.get("/api/training/detail", headers=KEY, params={"range": 7}).json()["sessions"]
    one = client.get(f"/api/training/sessions/{hand}", headers=KEY).json()

    by_id = {session["id"]: session for session in summary}
    swim_id = next(sid for sid, session in by_id.items() if sid != hand)
    assert by_id[hand]["device"]["origin"] == "linked" and by_id[hand]["entries"] == 2
    assert by_id[swim_id]["device"] == {
        "source": "garmin",
        "source_id": "g-swim",
        "origin": "imported",
        "edited": False,
        "activity": "lap_swimming",
        "start_datetime": f"{D}T12:00:00",
        "end_datetime": None,
        "duration_minutes": 40,
        "distance_meters": 1500.0,
        "calories": None,
        "intensity": "",
        "avg_hr": None,
        "max_hr": None,
        "aerobic_effect": None,
        "anaerobic_effect": None,
        "training_load": None,
        "perceived_effort": None,
        "feel": None,
    }
    assert by_id[swim_id]["volume_kg"] == 0, "a device session adds no volume"
    assert {s["id"]: s["device"]["source_id"] for s in detail} == {hand: "g-gym", swim_id: "g-swim"}
    assert (one["device"]["source_id"], len(one["entries"])) == ("g-gym", 2)


def test_the_weekly_training_count_includes_device_sessions(synced):
    client, _hand = synced
    week_start = date.today() - timedelta(days=date.today().weekday())
    expected = 2 if date.fromisoformat(D) >= week_start else 0

    assert client.get("/api/summary", headers=KEY).json()["training_week"]["sessions"] == expected


def test_mcp_reads_device_workouts_on_both_entry_points(synced, client, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    rest = TestClient(app, headers=KEY)
    rest.portal = client.portal
    monkeypatch.setattr(virgil_mcp, "_client", rest)

    hosted = _tool_result(client, "get_wearable_workouts", {"start": D, "end": D, "source": "garmin"})
    stdio = virgil_mcp.get_wearable_workouts(start=D, end=D)
    training = _tool_result(client, "get_training", {"days": 7})

    assert [w["source_id"] for w in hosted["workouts"]] == ["g-gym", "g-swim"]
    assert [w["source_id"] for w in stdio["workouts"]] == ["g-gym", "g-swim", "o-walk"]
    assert sorted(s["device"]["source_id"] for s in training["sessions"]) == ["g-gym", "g-swim"]
    with pytest.raises(virgil_mcp.ToolError, match="422"):
        virgil_mcp.get_wearable_workouts(source="fitbit")


def test_the_training_day_shows_the_device_data_and_offers_sets_for_an_import(synced):
    client, hand = synced

    html = client.get("/training", params={"year": D[:4], "day": D}).text

    assert html.count("data-training-device=") == 2
    assert "Lap swimming" in html and "from Garmin" in html and "1.5 km" in html
    swim_id = _session_of(user_db_path(), "g-swim")
    assert f'action="/training/session/{swim_id}/manual"' in html
    assert f'action="/training/session/{hand}/manual"' not in html, "the linked session already has sets"


def test_an_export_round_trips_links_and_deleted_markers(account, tmp_path):
    from app.services.data_transfer import _stage, export_document

    _workout(account, "g-1", "running")
    _workout(account, "g-2", "cycling", start="10:00")
    _feed(account)
    _sql(
        account,
        "DELETE FROM training_sessions WHERE id = (SELECT session_id FROM training_device_links WHERE source_id = 'g-2')",
    )
    original = _rows(account, "SELECT * FROM training_device_links ORDER BY id")

    async def scenario():
        db = await _open(account)
        try:
            document = await export_document(db)
        finally:
            await db.close()
        bundle = tmp_path / "bundle.json"
        bundle.write_text(json.dumps(document))
        return await _stage(bundle, tmp_path / "staged.db")

    report = asyncio.run(scenario())

    assert report["counts"]["training_device_links"] == 2
    assert _rows(tmp_path / "staged.db", "SELECT * FROM training_device_links ORDER BY id") == original
    assert [row["session_id"] is None for row in original] == [False, True]


def test_an_export_made_before_the_links_still_imports(tmp_path):
    from app.migrations.runner import run_migrations
    from app.services.data_transfer import _stage, export_document

    old = tmp_path / "old.db"

    async def scenario():
        db = await aiosqlite.connect(old)
        db.row_factory = aiosqlite.Row
        try:
            await run_migrations(db, up_to=42)
            await db.execute("INSERT INTO training_sessions (date, notes) VALUES ('2026-11-02', 'ring rows')")
            await db.commit()
            document = await export_document(db)
        finally:
            await db.close()
        assert document["schema_version"] == 42 and "training_device_links" not in document["tables"]
        bundle = tmp_path / "bundle.json"
        bundle.write_text(json.dumps(document))
        return await _stage(bundle, tmp_path / "staged.db")

    report = asyncio.run(scenario())

    assert (report["counts"]["training_sessions"], report["counts"]["training_device_links"]) == (1, 0)


@pytest.mark.parametrize(
    ("activity", "gym"),
    [
        ("strength_training", True),
        ("strengthTraining", True),
        ("Strength Training", True),
        ("hiit", True),
        ("indoor_cardio", True),
        ("running", False),
        ("lap_swimming", False),
        ("walking", False),
        ("", False),
        (None, False),
    ],
)
def test_which_device_activities_count_as_gym_work(activity, gym):
    assert device_training.is_gym(activity) is gym
