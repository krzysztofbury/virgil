"""The main device's workouts in the training log (ADR 0049).

After each wearable sync, every workout of the account's main device
(`wearable_source.effective_primary_source`) is reconciled with the training
log, so the first sync after an upgrade is also the backfill:

- A workout with no link yet joins the earliest session logged by hand on its
  date when both are gym work (`GYM_ACTIVITIES`), and otherwise becomes a
  session of its own. The training log's hand-logged sessions are gym work, so
  a run, a swim or a ride never joins one. Workouts and hand-logged sessions
  are paired one to one, earliest start with lowest id.
- A date that already holds a link from another device is not fed by this one,
  so switching the main device cannot log one workout twice.
- An imported session the user has not edited follows the device; a linked
  session keeps its date, duration, notes and sets and only gains device data.
  An untouched gym import without sets moves onto a session the user logs by
  hand on its date later.
- An edited session is never changed again, and a deleted one (a link without
  a session) is never recreated.
"""

import logging
import re
from datetime import date

from app.services.wearable_source import effective_primary_source

logger = logging.getLogger(__name__)

# Why: Garmin sends typeKey (strength_training, hiit, indoor_cardio); Oura sends its own names, folded to snake_case.
GYM_ACTIVITIES = frozenset(
    {
        "strength_training",
        "functional_strength_training",
        "traditional_strength_training",
        "weight_training",
        "weightlifting",
        "hiit",
        "high_intensity_interval_training",
        "crossfit",
        "cross_training",
        "circuit_training",
        "functional_training",
        "bootcamp",
        "indoor_cardio",
        "cardio_training",
        "fitness_equipment",
    }
)

DEVICE_COLUMNS = (
    "date",
    "activity",
    "start_datetime",
    "end_datetime",
    "duration_minutes",
    "distance_meters",
    "calories",
    "intensity",
    "avg_hr",
    "max_hr",
    "aerobic_effect",
    "anaerobic_effect",
    "training_load",
    "perceived_effort",
    "feel",
)
_SESSION_MINUTES_MAX = 1440


def activity_key(activity: str | None) -> str:
    """`strengthTraining`, `Strength Training` and `strength-training` all fold to `strength_training`."""
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", (activity or "").strip())
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def is_gym(activity: str | None) -> bool:
    return activity_key(activity) in GYM_ACTIVITIES


def _session_minutes(minutes) -> int | None:
    if not isinstance(minutes, int | float) or isinstance(minutes, bool) or minutes < 1:
        return None
    return min(round(minutes), _SESSION_MINUTES_MAX)


async def mark_edited(db, session_id: int) -> None:
    """The user changed this session, so no later sync may change it. Runs inside the caller's write."""
    await db.execute("UPDATE training_device_links SET edited = 1 WHERE session_id = ?", (session_id,))


async def feed_training_log(db) -> bool:
    """Reconcile the main device's workouts with the training log; never raises.

    The wearable rows are already committed by the sync, so a failure here
    rolls back only the log's changes, which the next sync makes instead.
    """
    try:
        await _feed(db)
    except Exception:
        logger.exception("Device workouts not fed to the training log; the next sync retries")
        if db.in_transaction:
            await db.rollback()
        return False
    return True


async def _feed(db) -> None:
    if db.in_transaction:
        raise RuntimeError("Feeding the training log needs a connection without pending writes")
    today = date.today().isoformat()
    await db.execute("BEGIN IMMEDIATE")
    try:
        source = await effective_primary_source(db)
        held_by_other = {
            row["date"]
            for row in await db.execute_fetchall(
                "SELECT DISTINCT date FROM training_device_links WHERE source != ?", (source,)
            )
        }
        links = {
            row["source_id"]: dict(row)
            for row in await db.execute_fetchall(
                "SELECT l.*, s.id AS live_session FROM training_device_links l "
                "LEFT JOIN training_sessions s ON s.id = l.session_id WHERE l.source = ?",
                (source,),
            )
        }
        workouts = await db.execute_fetchall(
            "SELECT * FROM wearable_workouts WHERE source = ? AND date <= ? "
            "ORDER BY date, start_datetime IS NULL, start_datetime, id",
            (source, today),
        )
        for row in workouts:
            workout = dict(row)
            link = links.get(workout["source_id"])
            if link is None:
                if workout["date"] not in held_by_other:
                    await _link_or_import(db, source, workout)
            elif link["live_session"] is not None and not link["edited"]:
                await _follow(db, link, workout)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise


async def _hand_logged_session(db, day: str) -> int | None:
    rows = await db.execute_fetchall(
        "SELECT s.id FROM training_sessions s WHERE s.date = ? "
        "AND NOT EXISTS (SELECT 1 FROM training_device_links l WHERE l.session_id = s.id) "
        "ORDER BY s.id LIMIT 1",
        (day,),
    )
    return rows[0]["id"] if rows else None


async def _link_or_import(db, source: str, workout: dict) -> None:
    session_id = await _hand_logged_session(db, workout["date"]) if is_gym(workout["activity"]) else None
    origin = "linked"
    if session_id is None:
        origin = "imported"
        cursor = await db.execute(
            "INSERT INTO training_sessions (date, duration_minutes, notes) VALUES (?, ?, '')",
            (workout["date"], _session_minutes(workout["duration_minutes"])),
        )
        session_id = cursor.lastrowid
    columns = ", ".join(DEVICE_COLUMNS)
    marks = ", ".join("?" for _ in DEVICE_COLUMNS)
    await db.execute(
        f"INSERT INTO training_device_links (source, source_id, session_id, origin, {columns}) "  # noqa: S608
        f"VALUES (?, ?, ?, ?, {marks})",
        (source, workout["source_id"], session_id, origin, *(workout[column] for column in DEVICE_COLUMNS)),
    )


async def _follow(db, link: dict, workout: dict) -> None:
    session_id = link["session_id"]
    if link["origin"] == "imported" and is_gym(workout["activity"]):
        session_id = await _join_later_hand_log(db, link, workout["date"]) or session_id
    if any(link[column] != workout[column] for column in DEVICE_COLUMNS):
        assignments = ", ".join(f"{column} = ?" for column in DEVICE_COLUMNS)
        await db.execute(
            f"UPDATE training_device_links SET {assignments}, updated_at = datetime('now') WHERE id = ?",  # noqa: S608
            (*(workout[column] for column in DEVICE_COLUMNS), link["id"]),
        )
    if link["origin"] == "imported" and session_id == link["session_id"]:
        await db.execute(
            "UPDATE training_sessions SET date = ?, duration_minutes = ? WHERE id = ? "
            "AND (date IS NOT ? OR duration_minutes IS NOT ?)",
            (
                workout["date"],
                _session_minutes(workout["duration_minutes"]),
                session_id,
                workout["date"],
                _session_minutes(workout["duration_minutes"]),
            ),
        )


async def _join_later_hand_log(db, link: dict, day: str) -> int | None:
    """Move an untouched gym import without sets onto a session logged by hand on its date since."""
    pending = await db.execute_fetchall(
        "SELECT wod_parsed IS NOT NULL AS pending, "
        "EXISTS(SELECT 1 FROM training_entries WHERE session_id = s.id) AS has_sets "
        "FROM training_sessions s WHERE s.id = ?",
        (link["session_id"],),
    )
    if not pending or pending[0]["pending"] or pending[0]["has_sets"]:
        return None
    hand = await _hand_logged_session(db, day)
    if hand is None:
        return None
    await db.execute(
        "UPDATE training_device_links SET session_id = ?, origin = 'linked', updated_at = datetime('now') WHERE id = ?",
        (hand, link["id"]),
    )
    await db.execute("DELETE FROM training_sessions WHERE id = ?", (link["session_id"],))
    return hand


async def device_by_session(db, session_ids: list[int]) -> dict[int, dict]:
    """The device data shown with each of these sessions, keyed by session id."""
    if not session_ids:
        return {}
    marks = ",".join("?" for _ in session_ids)
    rows = await db.execute_fetchall(
        f"SELECT session_id, source, source_id, origin, edited, {', '.join(DEVICE_COLUMNS)} "  # noqa: S608
        f"FROM training_device_links WHERE session_id IN ({marks})",
        session_ids,
    )
    return {row["session_id"]: device_view(row) for row in rows}


def device_view(row) -> dict:
    view = {key: row[key] for key in ("source", "source_id", "origin", *DEVICE_COLUMNS) if key != "date"}
    view["edited"] = bool(row["edited"])
    return view
