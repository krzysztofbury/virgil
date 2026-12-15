import calendar
import json
import logging
import sqlite3
from datetime import date, timedelta
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.feedback import error_redirect, success_redirect
from app.i18n import N_, LocalizedError, _, month_short, ngettext
from app.main import templates
from app.services.device_training import device_by_session, mark_edited
from app.services.job_producers import ActiveWorkloadConflictError
from app.services.llm_jobs import enqueue_paid_llm_job, paid_llm_job_key
from app.services.movement_vocab import EQUIPMENT, valid_equipment
from app.services.ranges import range_context, range_start
from app.services.training_log import (
    DURATION_MINUTES_MAX,
    DURATION_SECONDS_MAX,
    REPS_MAX,
    WEIGHT_KG_MAX,
    TrainingWriteError,
    delete_entry,
    update_entry,
)
from app.services.wearable_source import SOURCE_NAMES
from app.services.wod_movements import resolve_movement
from app.services.wod_parser import canonical_movements
from app.user_db import get_user_db_from_request
from app.validation import past_or_today, truncate, valid_date

WOD_PARSE_JOB_KIND = "wod_parse"

EQUIPMENT_LABELS = {
    "barbell": "barbell",
    "dumbbell": "dumbbell",
    "kettlebell": "kettlebell",
    "plate": "plate",
    "bodyweight": "bodyweight",
    "ball": "ball",
    "band": "band",
    "machine": "machine",
    "other": "other",
}

logger = logging.getLogger(__name__)

router = APIRouter()


# Why: one row too many rejects the whole confirm, so the template stops adding rows at this number.
MAX_CONFIRM_ENTRIES = 200

# Why: see docs/adr/0032-wod-capture-and-confirm-keep-the-note.md
SEED_ROWS_ON_PARSE_FAILURE = 5

# Why: a bounded list keeps one bad parse from building a redirect URL nothing will accept.
MAX_SKIPPED_NAMED = 5

# Why: a hand-typed year must not send nonsense to SQLite and calendar, yet imported history stays.
MIN_HISTORY_YEAR = date.min.year
MAX_HISTORY_YEAR = date.max.year

# Why: a pending list longer than this means something upstream is wrong, so the page says so.
MAX_PENDING_LISTED = 50
MAX_DAY_SESSIONS = 20
MAX_PB_SOURCE_ENTRIES = 10000
MAX_PB_MOVEMENTS = 50
MAX_PB_RECORDS_PER_MOVEMENT = 12
# Why: training keeps its own names, so "Pull-ups" here meets the library's "Pull-up" by alias.
_PB_LIBRARY_JOIN = """LEFT JOIN exercise_library lib ON lib.id = COALESCE(
               (SELECT id FROM exercise_library WHERE name = tex.name COLLATE NOCASE),
               (SELECT library_id FROM exercise_aliases WHERE alias = tex.name)
           )"""
# Why: a bare set counts only on a bodyweight movement, by the effort it is measured in (reps or time).
_PB_COUNTED = """tex.section = 'Core'
             AND (te.weight > 0 OR (lib.default_equipment = 'bodyweight'
                  AND CASE WHEN tex.metric = 'time' THEN te.duration > 0 ELSE te.reps > 0 END))"""


# Why: a flat library listing makes the user scan 70 rows for the movement they did last week.
RECENT_MOVEMENT_DAYS = 60
RECENT_MOVEMENT_LIMIT = 8


async def movement_tags(db) -> dict[str, list[str]]:
    """Library name -> its tags, for the picker only.

    Deliberately not folded into canonical_movements(): that function builds the
    parser's prompt vocabulary, it runs on every parse, and its test fixture
    creates exercise_library without the tag table. A picker concern does not
    belong on that path.
    """
    rows = await db.execute_fetchall(
        "SELECT l.name, t.tag FROM exercise_library l "
        "JOIN exercise_library_tags t ON t.library_id = l.id "
        "WHERE l.archived = 0"
    )
    tags: dict[str, list[str]] = {}
    for r in rows:
        tags.setdefault(r["name"], []).append(r["tag"])
    for names in tags.values():
        names.sort()
    return tags


async def recent_movements(db, limit: int = RECENT_MOVEMENT_LIMIT) -> list[str]:
    """Movement names the user logged most recently, newest first."""
    assert limit > 0, f"limit must be positive, got {limit}"
    today = date.today()
    since = (today - timedelta(days=RECENT_MOVEMENT_DAYS)).isoformat()
    rows = await db.execute_fetchall(
        "SELECT tex.name AS name, MAX(ts.date) AS last_date "
        "FROM training_entries te "
        "JOIN training_sessions ts ON te.session_id = ts.id "
        "JOIN training_exercises tex ON te.exercise_id = tex.id "
        "WHERE ts.date BETWEEN ? AND ? GROUP BY tex.name ORDER BY last_date DESC LIMIT ?",
        (since, today.isoformat(), limit),
    )
    return [r["name"] for r in rows]


def _as_input(value) -> str:
    """A stored value as an HTML input value: None becomes blank, never "None"."""
    return "" if value is None else str(value)


def _blank_row(index: int, unmatched_label: str = "") -> dict:
    return {
        "index": index,
        "movement": "",
        "set_number": "1",
        "reps": "",
        "weight": "",
        "duration": "",
        "equipment": "",
        "note": "",
        "unmatched_label": unmatched_label,
    }


def _confirm_rows(parsed: dict, seed_rows: int) -> list[dict]:
    """The confirm screen's rows, in one list, numbered once.

    The template used to build parsed rows, unmatched rows, seed rows and
    Alpine rows from four copies of the same markup, each with its own index
    arithmetic. One list with one index per row removes that duplication, and
    it gives confirm_wod something to re-render a rejected submission from.

    seed_rows is 0 when there is no vocabulary to pick from: a select whose only
    option is "skip" is a manual-entry path that cannot write anything.
    """
    rows: list[dict] = []
    for entry in parsed.get("entries") or []:
        if not isinstance(entry, dict):
            # Why: as in the parser's own guard, a non-object carries no movement name to render or resolve.
            logger.warning("confirm rows skipped a non-object entry: %r", entry)
            continue
        rows.append(
            {
                "index": len(rows),
                "movement": _as_input(entry.get("movement")),
                "set_number": _as_input(entry.get("set_number")) or "1",
                "reps": _as_input(entry.get("reps")),
                "weight": _as_input(entry.get("weight")),
                "duration": _as_input(entry.get("duration")),
                "equipment": _as_input(entry.get("equipment")),
                "note": _as_input(entry.get("note")),
                "unmatched_label": "",
            }
        )
    for name in parsed.get("unmatched") or []:
        rows.append(_blank_row(len(rows), unmatched_label=str(name)))
    if not rows:
        rows = [_blank_row(i) for i in range(seed_rows)]
    return rows


def _parse_int_in_range(raw, minimum: int, maximum: int) -> int | None:
    """Parse a form value as int within [minimum, maximum]; None if invalid."""
    try:
        value = int(raw)
    except ValueError, TypeError:
        return None
    if value < minimum or value > maximum:
        return None
    return value


class _ConfirmRejected(LocalizedError):
    """A /training/wod/confirm field was present but failed validation.

    Distinct from "absent/blank", which is a normal unset value (e.g. no
    weight for a bodyweight movement). Silently coercing an out-of-range
    value to None or a clamped default is the exact shape this branch keeps
    reproducing (set_number ... or 1, an MCP `if v` filter, a settings no-op)
    — it lets the user's already-reviewed workout vanish or collide without a
    trace. Raising here aborts the whole submission instead, loudly, before
    anything is written.
    """

    labels = {
        "reps": N_("Reps"),
        "weight": N_("Weight"),
        "duration": N_("Duration"),
        "set_number": N_("Set number"),
        "set": N_("Set"),
        "time": N_("Time"),
    }


def _confirm_int(raw, minimum: int, maximum: int, field: str, row: int) -> int | None:
    """Strict per-row integer parse for the confirm screen.

    Blank/absent -> None (nothing was entered, that's fine). Present but not
    an integer, or outside [minimum, maximum] -> raises _ConfirmRejected
    naming the row and field, so B2 (out-of-range values silently discarded)
    cannot recur here.
    """
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = int(raw)
    except TypeError, ValueError:
        raise _ConfirmRejected(
            N_('row {row}: {field} "{raw}" is not a whole number'), row=row + 1, field=field, raw=raw
        ) from None
    if value < minimum or value > maximum:
        raise _ConfirmRejected(
            N_("row {row}: {field}={value} is outside [{low}, {high}]"),
            row=row + 1,
            field=field,
            value=value,
            low=minimum,
            high=maximum,
        )
    return value


def _confirm_float(raw, minimum: float, maximum: float, field: str, row: int) -> float | None:
    """Strict per-row float parse for the confirm screen. See `_confirm_int`."""
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = float(raw)
    except TypeError, ValueError:
        raise _ConfirmRejected(
            N_('row {row}: {field} "{raw}" is not a number'), row=row + 1, field=field, raw=raw
        ) from None
    if value < minimum or value > maximum:
        raise _ConfirmRejected(
            N_("row {row}: {field}={value} is outside [{low}, {high}]"),
            row=row + 1,
            field=field,
            value=value,
            low=minimum,
            high=maximum,
        )
    return value


async def _current_job(db, job_id: int | None) -> dict | None:
    from app.routers.jobs import current_job_view

    return await current_job_view(db, job_id)


def _training_calendar(selected_year: int, summaries_by_date: dict[str, dict], today: date) -> list[dict]:
    """Build the dashboard-style month grid with training-specific intensity."""
    months = []
    for month in range(1, 13):
        days = []
        for day_number in range(1, calendar.monthrange(selected_year, month)[1] + 1):
            day_date = date(selected_year, month, day_number)
            day_iso = day_date.isoformat()
            day_summary = summaries_by_date.get(day_iso)
            session_count = day_summary["session_count"] if day_summary else 0
            total_minutes = day_summary["total_minutes"] if day_summary else 0
            intensity = 0
            if session_count:
                if total_minutes >= 90:
                    intensity = 3
                elif total_minutes >= 45:
                    intensity = 2
                else:
                    intensity = 1

            summary = ngettext("{date}: {num} session", "{date}: {num} sessions", session_count).format(
                date=day_iso, num=session_count
            )
            if total_minutes:
                summary += f", {total_minutes} min"

            days.append(
                {
                    "date": day_iso,
                    "session_count": session_count,
                    "total_minutes": total_minutes,
                    "intensity": intensity,
                    "is_today": day_date == today,
                    "is_future": day_date > today,
                    "summary": summary,
                }
            )
        months.append(
            {
                "name": month_short(month),
                "first_weekday": date(selected_year, month, 1).weekday(),
                "days": days,
            }
        )
    return months


async def _training_day_details(
    db, selected_day: str | None, before_id: int | None, after_id: int | None
) -> tuple[list[dict], bool, bool]:
    """Load one bounded keyset page of sessions and sets for a selected day."""
    if selected_day is None:
        return [], False, False

    if before_id is not None:
        clause, cursor, order = "AND id < ?", before_id, "DESC"
    elif after_id is not None:
        clause, cursor, order = "AND id > ?", after_id, "ASC"
    else:
        clause, cursor, order = "", None, "DESC"
    params = (selected_day, cursor, MAX_DAY_SESSIONS) if cursor is not None else (selected_day, MAX_DAY_SESSIONS)
    rows = await db.execute_fetchall(
        f"SELECT * FROM training_sessions WHERE date = ? {clause} ORDER BY id {order} LIMIT ?",  # noqa: S608
        params,
    )
    sessions = [dict(row) for row in rows]
    if after_id is not None:
        sessions.reverse()
    if not sessions:
        if before_id is not None or after_id is not None:
            raise HTTPException(status_code=404, detail="Training history cursor has no sessions")
        return [], False, False

    session_ids = [session["id"] for session in sessions]
    placeholders = ",".join("?" * len(session_ids))
    entry_counts = await db.execute_fetchall(
        f"""SELECT session_id, COUNT(*) AS entry_count
            FROM training_entries WHERE session_id IN ({placeholders})
            GROUP BY session_id""",  # noqa: S608
        session_ids,
    )
    entry_count_by_session = {row["session_id"]: row["entry_count"] for row in entry_counts}
    entry_rows = await db.execute_fetchall(
        f"""WITH ranked AS (
                SELECT te.*, tex.name AS exercise_name, tex.section, tex.metric,
                       tex.display_order,
                       ROW_NUMBER() OVER (
                           PARTITION BY te.session_id
                           ORDER BY tex.display_order, te.set_number, te.id
                       ) AS entry_rank
                FROM training_entries te
                JOIN training_exercises tex ON te.exercise_id = tex.id
                WHERE te.session_id IN ({placeholders})
            )
            SELECT * FROM ranked WHERE entry_rank <= ?
            ORDER BY session_id DESC, display_order, set_number, id""",  # noqa: S608
        (*session_ids, MAX_CONFIRM_ENTRIES),
    )
    entries_by_session: dict[int, list[dict]] = {}
    for entry in entry_rows:
        entries_by_session.setdefault(entry["session_id"], []).append(dict(entry))

    parsing_rows = await db.execute_fetchall(
        f"""SELECT json_extract(payload_json, '$.session_id') AS session_id FROM jobs
            WHERE kind = ? AND status IN ('queued', 'running')
              AND json_extract(payload_json, '$.session_id') IN ({placeholders})""",  # noqa: S608
        (WOD_PARSE_JOB_KIND, *session_ids),
    )
    parsing_ids = {row["session_id"] for row in parsing_rows}
    devices = await device_by_session(db, session_ids)
    for session in sessions:
        session["device"] = devices.get(session["id"])
        session["entry_count"] = entry_count_by_session.get(session["id"], 0)
        session["entries"] = entries_by_session.get(session["id"], [])
        session["entries_overflow"] = session["entry_count"] > len(session["entries"])
        session["parsing"] = session["id"] in parsing_ids
        session["stranded"] = (
            bool(session["notes"] or session["device"])
            and session["entry_count"] == 0
            and not session["wod_parsed"]
            and not session["parsing"]
        )

    bounds = await db.execute_fetchall(
        """SELECT
               EXISTS(SELECT 1 FROM training_sessions WHERE date = ? AND id > ?) AS has_newer,
               EXISTS(SELECT 1 FROM training_sessions WHERE date = ? AND id < ?) AS has_older""",
        (selected_day, sessions[0]["id"], selected_day, sessions[-1]["id"]),
    )
    return sessions, bool(bounds[0]["has_newer"]), bool(bounds[0]["has_older"])


@router.get("/training", response_class=HTMLResponse)
async def training_page(
    request: Request,
    year: int | None = None,
    day: str | None = None,
    before_id: int | None = Query(None, ge=1),
    after_id: int | None = Query(None, ge=1),
    job_id: int | None = Query(None, ge=1),
):
    db = get_user_db_from_request(request)

    # Why: a backdated capture fell off the newest-20 list with the only link back to its confirm screen.
    pending_rows = await db.execute_fetchall(
        "SELECT id, date, notes FROM training_sessions WHERE wod_parsed IS NOT NULL ORDER BY date DESC LIMIT ?",
        (MAX_PENDING_LISTED + 1,),
    )
    pending_sessions = [dict(p) for p in pending_rows]
    pending_overflow = len(pending_sessions) > MAX_PENDING_LISTED
    pending_sessions = pending_sessions[:MAX_PENDING_LISTED]

    today = date.today()
    requested_year = today.year if year is None else year
    selected_year = min(max(requested_year, MIN_HISTORY_YEAR), MAX_HISTORY_YEAR)
    year_start = date(selected_year, 1, 1).isoformat()
    year_end = date(selected_year, 12, 31).isoformat()

    summary_rows = await db.execute_fetchall(
        """SELECT date, COUNT(*) AS session_count,
                  COALESCE(SUM(duration_minutes), 0) AS total_minutes
           FROM training_sessions
           WHERE date >= ? AND date <= ?
           GROUP BY date ORDER BY date""",
        (year_start, year_end),
    )
    summaries_by_date = {row["date"]: dict(row) for row in summary_rows}
    training_months = _training_calendar(selected_year, summaries_by_date, today)
    training_days = [day for month in training_months for day in month["days"] if day["session_count"]]
    open_day = None
    day = valid_date(day) if day else None
    if day and date.fromisoformat(day).year == selected_year and day in summaries_by_date:
        open_day = day
    if before_id is not None and after_id is not None:
        raise HTTPException(status_code=422, detail="Use either before_id or after_id, not both")
    if open_day is None and (before_id is not None or after_id is not None):
        raise HTTPException(status_code=422, detail="A history cursor requires a selected training day")
    open_day_sessions, day_has_newer, day_has_older = await _training_day_details(db, open_day, before_id, after_id)
    open_day_summary = summaries_by_date.get(open_day) if open_day else None

    year_rows = await db.execute_fetchall(
        "SELECT DISTINCT CAST(substr(date, 1, 4) AS INTEGER) AS year FROM training_sessions ORDER BY year"
    )
    available_years = [
        row["year"]
        for row in year_rows
        if row["year"] is not None and MIN_HISTORY_YEAR <= row["year"] <= MAX_HISTORY_YEAR
    ]
    previous_year = max((value for value in available_years if value < selected_year), default=None)
    next_year = min((value for value in available_years if value > selected_year), default=None)

    monday = today - timedelta(days=today.weekday())
    monday_str = monday.isoformat()

    # Why: a plain count, since a join with entries would inflate it.
    session_count_row = await db.execute_fetchall(
        "SELECT COUNT(*) as cnt FROM training_sessions WHERE date BETWEEN ? AND ?",
        (monday_str, today.isoformat()),
    )
    kpi_sessions = session_count_row[0]["cnt"] if session_count_row else 0

    week_stats = await db.execute_fetchall(
        """SELECT
               SUM(CASE WHEN tex.section = 'Core' AND tex.metric = 'reps'
                        THEN te.reps * COALESCE(te.weight, 0) ELSE 0 END) as core_volume,
               SUM(CASE WHEN tex.metric = 'reps' THEN te.reps ELSE 0 END) as total_reps
           FROM training_entries te
           JOIN training_sessions ts ON te.session_id = ts.id
           JOIN training_exercises tex ON te.exercise_id = tex.id
           WHERE ts.date BETWEEN ? AND ?""",
        (monday_str, today.isoformat()),
    )
    kpi_volume = 0
    kpi_reps = 0
    if week_stats:
        row = week_stats[0]
        kpi_volume = round(row["core_volume"] or 0)
        kpi_reps = row["total_reps"] or 0

    pb_range = range_context(request, "personal-bests", drop=("before_id", "after_id"))
    pb_since = range_start(pb_range["range_weeks"], today).isoformat()
    pb_rows = await db.execute_fetchall(
        f"""SELECT tex.id AS exercise_id, tex.name, tex.metric, tex.display_order,
                  CASE WHEN tex.metric = 'time' THEN CAST(ROUND(te.duration) AS INTEGER) ELSE te.reps END AS effort,
                  te.weight, lib.default_equipment = 'bodyweight' AS added_load,
                  CASE WHEN te.equipment IS NOT NULL AND te.equipment IS NOT lib.default_equipment
                       THEN te.equipment END AS other_equipment
           FROM training_entries te
           JOIN training_sessions ts ON te.session_id = ts.id
           JOIN training_exercises tex ON te.exercise_id = tex.id
           {_PB_LIBRARY_JOIN}
           WHERE ts.date BETWEEN ? AND ? AND {_PB_COUNTED}
           ORDER BY ts.date DESC, te.id DESC LIMIT ?""",  # noqa: S608
        (pb_since, today.isoformat(), MAX_PB_SOURCE_ENTRIES + 1),
    )
    personal_bests_overflow = len(pb_rows) > MAX_PB_SOURCE_ENTRIES
    # Why: a 12 kg dumbbell hang snatch is not a 12 kg barbell one, so other equipment is its own record.
    personal_bests_by_id: dict[tuple, dict] = {}
    for row in pb_rows[:MAX_PB_SOURCE_ENTRIES]:
        other = row["other_equipment"]
        pb = personal_bests_by_id.setdefault(
            (row["exercise_id"], other),
            {
                "name": f"{row['name']} ({EQUIPMENT_LABELS.get(other, other)})" if other else row["name"],
                "metric": row["metric"],
                # Why: on a bodyweight movement the load is on top of the body (+20 kg).
                "added_load": bool(row["added_load"]) and not other,
                "display_order": row["display_order"],
                "max_weight": 0,
                "records_by_effort": {},
                "best_bare_effort": 0,
            },
        )
        if not row["weight"]:
            pb["best_bare_effort"] = max(pb["best_bare_effort"], row["effort"])
            continue
        pb["max_weight"] = max(pb["max_weight"], row["weight"])
        previous = pb["records_by_effort"].get(row["effort"], 0)
        pb["records_by_effort"][row["effort"]] = max(previous, row["weight"])
    ordered_pbs = sorted(personal_bests_by_id.values(), key=lambda pb: (pb["display_order"], pb["name"]))
    if len(ordered_pbs) > MAX_PB_MOVEMENTS:
        personal_bests_overflow = True
    personal_bests = []
    for pb in ordered_pbs[:MAX_PB_MOVEMENTS]:
        records = [
            {"effort": effort, "max_weight": max_weight}
            for effort, max_weight in sorted(
                pb.pop("records_by_effort").items(), key=lambda item: (item[0] is None, item[0] or 0)
            )
        ]
        # Why: a bare set beats only another bare set, so only the best of them is a record.
        if best_bare := pb.pop("best_bare_effort"):
            records.append({"effort": best_bare, "max_weight": 0})
        if len(records) > MAX_PB_RECORDS_PER_MOVEMENT:
            personal_bests_overflow = True
        pb["records"] = records[:MAX_PB_RECORDS_PER_MOVEMENT]
        personal_bests.append(pb)

    return templates.TemplateResponse(
        request,
        "training.html",
        {
            "request": request,
            "today": today.isoformat(),
            "kpi_sessions": kpi_sessions,
            "kpi_volume": kpi_volume,
            "kpi_reps": kpi_reps,
            "personal_bests": personal_bests,
            **pb_range,
            # Why: the card and its picker stay whenever another window could show a loaded Core set.
            "has_loaded_sets": bool(
                await db.execute_fetchall(
                    f"SELECT 1 FROM training_entries te JOIN training_exercises tex ON te.exercise_id = tex.id "  # noqa: S608
                    f"{_PB_LIBRARY_JOIN} WHERE {_PB_COUNTED} LIMIT 1"
                )
            ),
            # Why: one token per rendered page lets capture_wod tell a replay from a genuine second capture.
            "capture_token": uuid4().hex,
            "pending_sessions": pending_sessions,
            "pending_overflow": pending_overflow,
            "current_job": await _current_job(db, job_id),
            "selected_year": selected_year,
            "previous_year": previous_year,
            "next_year": next_year,
            "training_months": training_months,
            "training_days": training_days,
            "open_day": open_day,
            "open_day_summary": open_day_summary,
            "open_day_sessions": open_day_sessions,
            "movement_names": [m["name"] for m in await canonical_movements(db)] if open_day else [],
            "equipment_options": [(value, EQUIPMENT_LABELS[value]) for value in EQUIPMENT],
            "day_has_newer": day_has_newer,
            "day_has_older": day_has_older,
            "personal_bests_overflow": personal_bests_overflow,
            "device_names": SOURCE_NAMES,
        },
    )


async def _resolve_capture_replay(db, capture_token, session_date, wod_text, duration_int):
    """Decide what a refused capture_token means, and act on it.

    Returns `(replay_id, session_id)`. Exactly one is set: `replay_id` for a
    true replay, whose parse already exists, and `session_id` for a fresh row
    that still needs one. `(None, None)` means the claim failed for a reason
    this function must not guess at.

    The token is minted by GET /training, so ONE rendered page can submit it
    more than once. A double click carries the same token AND the same note:
    that is a replay, and the first session is the right destination. The back
    button is different. It restores the same page from the bfcache with the
    same token, and the user then types a DIFFERENT note. Treating that as a
    replay would redirect them to another session's confirm screen and drop the
    note they just wrote, silently. So the payload decides, not the token: same
    date and same text means replay, anything else is a new capture that gets
    its own row with no token to collide with.
    """
    owner = await db.execute_fetchall(
        "SELECT id, date, notes FROM training_sessions WHERE capture_token = ?", (capture_token,)
    )
    if not owner:
        # Why: no session owns the refused token, so the cause is something else; never write a second session.
        logger.warning("capture claim for token %r failed and matched no session", capture_token)
        return None, None

    row = owner[0]
    if row["date"] == session_date and (row["notes"] or "") == wod_text:
        logger.info("capture replay for token %r -> session %s", capture_token, row["id"])
        return row["id"], None

    logger.info("capture token %r reused with a new note - writing a fresh session", capture_token)
    cursor = await db.execute(
        "INSERT INTO training_sessions (date, duration_minutes, notes, capture_token) VALUES (?, ?, ?, NULL)",
        (session_date, duration_int, wod_text),
    )
    await db.commit()
    return None, cursor.lastrowid


@router.post("/training/wod")
async def capture_wod(request: Request):
    """Capture a free-text WOD note, parse it, and redirect to the confirm screen.

    Post/Redirect/Get: the parse result is persisted (training_sessions.wod_parsed)
    so GET /training/wod/confirm/{session_id} can render it without re-invoking the
    LLM. This is what stops a double-submit or an F5 from creating a second session
    and firing a second paid parse call — before this, replaying the POST created
    session #2, the confirm form silently rebound to it, and session #1 survived
    entry-less while still counting toward the weekly kpi_sessions KPI.

    The session row and the user's own words are still committed BEFORE the LLM is
    called, so a parser failure costs structure, never the record.
    """
    db = get_user_db_from_request(request)
    form = await request.form()

    session_date = form.get("date", date.today().isoformat())
    if not valid_date(session_date):
        return error_redirect(request, "/training", _("That training date is not valid."))
    session_date = past_or_today(session_date)
    if not session_date:
        return error_redirect(request, "/training", _("Choose a date of today or earlier."))

    wod_text = truncate(form.get("wod_text", "").strip(), 4000)
    if not wod_text:
        return error_redirect(request, "/training", _("Write a training note."))

    duration_int = _parse_int_in_range(form.get("duration_minutes"), 1, int(DURATION_MINUTES_MAX))

    # Why: see docs/adr/0032-wod-capture-and-confirm-keep-the-note.md
    capture_token = truncate(form.get("capture_token", "").strip(), 64) or None
    try:
        cursor = await db.execute(
            "INSERT INTO training_sessions (date, duration_minutes, notes, capture_token) VALUES (?, ?, ?, ?)",
            (session_date, duration_int, wod_text, capture_token),
        )
        session_id = cursor.lastrowid
        await db.commit()
    except sqlite3.IntegrityError:
        await db.rollback()
        replay_id, session_id = await _resolve_capture_replay(db, capture_token, session_date, wod_text, duration_int)
        if replay_id is not None:
            # Why: same token, same note: the first request already stored the parse.
            return success_redirect(
                request,
                f"/training/wod/confirm/{replay_id}",
                _("Training note saved. Check the entries before you save them."),
            )
        if session_id is None:
            return error_redirect(request, "/training", _("The training note could not be saved."))

    # Why: the note is already committed, so a worker parse that never runs costs structure, never the record.
    try:
        result = await enqueue_paid_llm_job(
            db,
            WOD_PARSE_JOB_KIND,
            {"session_id": session_id},
            idempotency_key=paid_llm_job_key(WOD_PARSE_JOB_KIND, str(session_id)),
        )
    except ActiveWorkloadConflictError:
        # Why: only a key owned by another kind lands here, so promise no parse that is not coming.
        return error_redirect(
            request,
            "/training",
            _("Note saved, but reading it could not be queued. Enter the sets by hand."),
        )
    except Exception:
        logger.exception("WOD parse enqueue failed for session %s", session_id)
        return error_redirect(
            request,
            "/training",
            _("Note saved, but reading it could not be queued. Enter the sets by hand."),
        )

    from app.routers.jobs import wake_worker_for

    wake_worker_for(request)

    return success_redirect(
        request,
        f"/training/wod/confirm/{session_id}?job_id={result.job_id}",
        _("Training note saved. Reading its entries."),
    )


async def _parse_job_in_flight(db, session_id: int) -> bool:
    """True while a queued or running parse still owes this session a result."""
    rows = await db.execute_fetchall(
        """SELECT 1 FROM jobs
           WHERE kind = ? AND status IN ('queued', 'running')
             AND json_extract(payload_json, '$.session_id') = ?
           LIMIT 1""",
        (WOD_PARSE_JOB_KIND, session_id),
    )
    return bool(rows)


@router.get("/training/wod/confirm/{session_id}", response_class=HTMLResponse)
async def wod_confirm_page(request: Request, session_id: int, job_id: int | None = Query(None, ge=1)):
    """Render the WOD confirmation screen from the STORED parse result.

    Never parses: a GET (including a plain browser refresh) must never invoke
    the LLM - that is the whole point of the worker persisting the result and
    this page only reading it.
    """
    db = get_user_db_from_request(request)
    rows = await db.execute_fetchall("SELECT id, date, wod_parsed FROM training_sessions WHERE id = ?", (session_id,))
    if not rows or not rows[0]["wod_parsed"]:
        if rows and await _parse_job_in_flight(db, session_id):
            # Why: the parse is still owed, and the page a redirect would land on cannot explain why.
            return templates.TemplateResponse(
                request,
                "wod_confirm.html",
                {
                    "request": request,
                    "awaiting_parse": True,
                    "session_id": session_id,
                    "session_date": rows[0]["date"],
                    "current_job": await _current_job(db, job_id),
                },
            )
        # Why: htmx follows a 303 inside its XHR and would swap the polled panel away, so HX-Redirect navigates.
        if request.headers.get("HX-Request") == "true":
            return Response(status_code=200, headers={"HX-Redirect": "/training"})
        return RedirectResponse("/training", status_code=303)

    session = rows[0]
    parsed = None
    unusable = ""
    try:
        parsed = json.loads(session["wod_parsed"])
    except json.JSONDecodeError, TypeError, ValueError:
        # Why: a corrupt stored value must not 500 this GET forever.
        unusable = "corrupt JSON"
    else:
        if not isinstance(parsed, dict):
            # Why: `null`, `[]` or `123` is valid JSON that would still reach parsed.get() as an AttributeError.
            unusable = f"{type(parsed).__name__}, not an object"

    if unusable:
        # Why: see docs/adr/0032-wod-capture-and-confirm-keep-the-note.md
        logger.warning("wod_parsed for session %s is unusable (%s) — clearing it", session_id, unusable)
        await db.execute("UPDATE training_sessions SET wod_parsed = NULL WHERE id = ?", (session_id,))
        await db.commit()
        return RedirectResponse("/training", status_code=303)

    try:
        movements = await canonical_movements(db)
        library_error = ""
    except AssertionError as exc:
        # Why: POST /api/library can grow the vocabulary past its assert after capture; degrade, never a lasting 500.
        logger.warning("WOD confirm movements list unavailable for session %s: %s", session_id, exc)
        movements = []
        library_error = str(exc)

    return await _render_confirm(
        request,
        session_id,
        session["date"],
        parsed=parsed,
        movements=movements,
        library_error=library_error,
        error=request.query_params.get("err", ""),
    )


async def _render_confirm(
    request: Request,
    session_id: int,
    session_date: str,
    *,
    parsed: dict | None = None,
    rows: list[dict] | None = None,
    movements: list[dict] | None = None,
    library_error: str = "",
    error: str = "",
) -> HTMLResponse:
    """Render the confirm screen. One renderer for the GET and for a refusal.

    Pass `parsed` for the GET and `rows` for a refusal, never both. A refusal
    renders the SUBMITTED rows: answering it with a redirect to this page's own
    GET rebuilt the form from the stored parse and threw away every edit the
    user had made, rows they had added included.

    A refusal therefore answers a POST with 200, which drops Post/Redirect/Get
    on that path alone. That is safe here: a refusal writes nothing and leaves
    wod_parsed armed, so a refresh re-posts the same values and earns the same
    refusal. The success path keeps its 303.
    """
    assert (parsed is None) != (rows is None), "pass parsed for the GET or rows for a refusal, never both"
    db = get_user_db_from_request(request)

    if movements is None:
        try:
            movements = await canonical_movements(db)
            library_error = ""
        except AssertionError as exc:
            logger.warning("WOD confirm movements list unavailable for session %s: %s", session_id, exc)
            movements = []
            library_error = str(exc)

    parsed = parsed or {}
    if rows is None:
        # Why: a picker whose only option is "skip" cannot write anything, so no vocabulary means no seed rows.
        rows = _confirm_rows(parsed, SEED_ROWS_ON_PARSE_FAILURE if movements else 0)
        parsed_row_count = len(parsed.get("entries") or []) + len(parsed.get("unmatched") or [])
    else:
        # Why: a re-render always has rows on screen, so the "nothing parsed" prose does not apply.
        parsed_row_count = len(rows)

    return templates.TemplateResponse(
        request,
        "wod_confirm.html",
        {
            "request": request,
            "session_id": session_id,
            "session_date": session_date,
            "rows": rows,
            "parsed_row_count": parsed_row_count,
            "parse_error": parsed.get("parse_error", ""),
            "dropped": parsed.get("dropped", 0),
            "movements": movements,
            "equipment_options": [(value, EQUIPMENT_LABELS[value]) for value in EQUIPMENT],
            "tags": await movement_tags(db),
            "recent": await recent_movements(db),
            "library_error": library_error,
            "seed_rows": SEED_ROWS_ON_PARSE_FAILURE,
            "max_entries": MAX_CONFIRM_ENTRIES,
            "error": error,
        },
    )


def _rows_from_form(form, entry_count: int) -> list[dict]:
    """The submitted rows, in the shape the template renders.

    Raw strings on purpose: the rejected value must come back on screen exactly
    as the user typed it, so they can see what the message is about.
    """
    rows: list[dict] = []
    for i in range(entry_count):
        rows.append(
            {
                "index": i,
                "movement": (form.get(f"entry_{i}_movement") or "").strip(),
                "set_number": str(form.get(f"entry_{i}_set_number") or "1"),
                "reps": str(form.get(f"entry_{i}_reps") or ""),
                "weight": str(form.get(f"entry_{i}_weight") or ""),
                "duration": str(form.get(f"entry_{i}_duration") or ""),
                "equipment": (form.get(f"entry_{i}_equipment") or "").strip(),
                "note": truncate(form.get(f"entry_{i}_note", ""), 200),
                "unmatched_label": "",
            }
        )
    return rows


@router.post("/training/wod/confirm")
async def confirm_wod(request: Request):
    """Persist the user-reviewed WOD entries against an existing session.

    Two safety properties, both from the 2026-07-30 review:

    B1 — replay safety. The write only proceeds if it can atomically flip
    `wod_parsed` from "set" to NULL for this session (`rowcount == 1`). A
    replayed POST (double submit, or Back-then-resubmit on the now-permanent
    GET /training/wod/confirm/{id} URL) finds `wod_parsed` already NULL and
    is redirected without writing anything — never a second set of entries.
    This makes the write at least as guarded as the GET, which already
    requires `wod_parsed IS NOT NULL` to render anything.

    B2 — no silent discard. Every field is parsed with `_confirm_int`/
    `_confirm_float`, which raise `_ConfirmRejected` for a value that is
    present but out of range (never silently None/clamped-to-1). Validation
    runs BEFORE the B1 consume step, so a rejected submission leaves
    `wod_parsed` untouched — the confirm screen is still there to retry
    against, not consumed by the very request that failed to write anything.
    """
    db = get_user_db_from_request(request)
    form = await request.form()

    session_id = _parse_int_in_range(form.get("session_id"), 1, 2**31 - 1)
    if session_id is None:
        return error_redirect(request, "/training", _("That training session id is not valid."))

    # Why: see docs/adr/0032-wod-capture-and-confirm-keep-the-note.md
    if form.get("action") == "discard":
        cursor = await db.execute(
            "UPDATE training_sessions SET wod_parsed = NULL WHERE id = ? AND wod_parsed IS NOT NULL",
            (session_id,),
        )
        if cursor.rowcount == 0:
            logger.warning("WOD discard for session %s matched nothing (unknown id or already settled)", session_id)
            await db.commit()
            return error_redirect(
                request, "/training", _("Entries not discarded: the session is unknown or out of date.")
            )
        await db.commit()
        return success_redirect(request, "/training", _("Entries discarded. The training note is kept."))

    entry_count_raw = form.get("entry_count")
    entry_count = _parse_int_in_range(entry_count_raw, 0, MAX_CONFIRM_ENTRIES)
    if entry_count is None:
        # Why: a missing entry_count is a lost hidden field, not a row-count problem, and a retry cannot fix it.
        logger.warning(
            "WOD confirm rejected for session %s: entry_count=%r out of [0, 200]", session_id, entry_count_raw
        )
        blank = entry_count_raw is None or str(entry_count_raw).strip() == ""
        message = (
            _("The form arrived incomplete - reload the page and try again. The note is saved.")
            if blank
            else _("Too many entries at once - try again.")
        )
        return error_redirect(request, f"/training/wod/confirm/{session_id}", message)

    parsed_rows: list[tuple[str, int, int | None, float | None, float | None, str, str | None]] = []
    try:
        for i in range(entry_count):
            movement = (form.get(f"entry_{i}_movement") or "").strip()
            set_number = _confirm_int(form.get(f"entry_{i}_set_number"), 1, 100, "set", i)
            reps = _confirm_int(form.get(f"entry_{i}_reps"), 0, REPS_MAX, "reps", i)
            weight = _confirm_float(form.get(f"entry_{i}_weight"), 0, WEIGHT_KG_MAX, "weight", i)
            duration = _confirm_float(form.get(f"entry_{i}_duration"), 0, DURATION_SECONDS_MAX, "time", i)
            note = truncate(form.get(f"entry_{i}_note", ""), 200)
            equipment = (form.get(f"entry_{i}_equipment") or "").strip() or None
            if not valid_equipment(equipment):
                raise _ConfirmRejected(N_('row {row}: unknown equipment "{equipment}"'), row=i + 1, equipment=equipment)
            parsed_rows.append(
                (movement, set_number if set_number is not None else 1, reps, weight, duration, note, equipment)
            )
    except _ConfirmRejected as exc:
        logger.warning("WOD confirm rejected for session %s: %s", session_id, exc)
        date_rows = await db.execute_fetchall("SELECT date FROM training_sessions WHERE id = ?", (session_id,))
        session_date = date_rows[0]["date"] if date_rows else date.today().isoformat()
        return await _render_confirm(
            request,
            session_id,
            session_date,
            rows=_rows_from_form(form, entry_count),
            error=_("{reason}. The rest of the form is kept - fix that one field and save again.").format(
                reason=exc.localized()
            ),
        )

    # Why: see docs/adr/0032-wod-capture-and-confirm-keep-the-note.md
    pending_rows = await db.execute_fetchall("SELECT wod_parsed FROM training_sessions WHERE id = ?", (session_id,))
    pending = pending_rows[0]["wod_parsed"] if pending_rows else None
    cursor = await db.execute(
        "UPDATE training_sessions SET wod_parsed = NULL WHERE id = ? AND wod_parsed IS NOT NULL",
        (session_id,),
    )
    if cursor.rowcount != 1:
        await db.commit()
        return error_redirect(request, "/training", _("Entries not saved: the session is unknown or out of date."))

    rows: list[tuple] = []
    skipped: list[str] = []
    for movement, set_number, reps, weight, duration, note, equipment in parsed_rows:
        exercise_id = await resolve_movement(db, movement)
        if exercise_id is None:
            # Why: a blank movement is the deliberate skip, but a named one that resolves to nothing needs a report.
            if movement:
                skipped.append(movement)
            continue
        rows.append((session_id, exercise_id, set_number, reps, weight, duration, note, equipment))

    if not rows:
        # Why: see docs/adr/0032-wod-capture-and-confirm-keep-the-note.md
        assert pending is not None, f"session {session_id}: consume succeeded but no pending parse was read"
        await db.execute(
            "UPDATE training_sessions SET wod_parsed = ? WHERE id = ? AND wod_parsed IS NULL",
            (pending, session_id),
        )
        await db.commit()
        logger.warning("WOD confirm resolved no movements for session %s; parse re-armed", session_id)
        return error_redirect(
            request,
            f"/training/wod/confirm/{session_id}",
            _(
                "No row named a known movement, so nothing was saved. "
                'Pick a movement from the list, or use "Discard entries" if the note is enough.'
            ),
        )

    await db.executemany(
        "INSERT INTO training_entries (session_id, exercise_id, set_number, reps, weight, duration, notes, equipment) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    await mark_edited(db, session_id)
    await db.commit()

    if skipped:
        names = ", ".join(sorted(set(skipped))[:MAX_SKIPPED_NAMED])
        message = ngettext(
            "Saved {saved} of {total} row. Skipped movements that are not in the library: {names}. "
            "Add them in Settings and log them with another note.",
            "Saved {saved} of {total} rows. Skipped movements that are not in the library: {names}. "
            "Add them in Settings and log them with another note.",
            len(rows) + len(skipped),
        ).format(saved=len(rows), total=len(rows) + len(skipped), names=names)
        logger.warning("WOD confirm skipped unresolved movements for session %s: %s", session_id, names)
        return success_redirect(request, "/training", message)
    return success_redirect(
        request,
        "/training",
        ngettext("Saved {num} training entry.", "Saved {num} training entries.", len(rows)).format(num=len(rows)),
    )


@router.post("/training/session/{session_id}/manual")
async def arm_manual_entry(request: Request, session_id: int):
    """Arm an empty parse so a stranded session can gain entries.

    The confirm GET needs a non-NULL wod_parsed to render anything, so an empty
    one gives the user the same manual seed rows a failed parse already gets.

    Refused for a session that has entries or a pending parse: re-arming either
    offers a second write against a session that is already settled.
    """
    db = get_user_db_from_request(request)
    rows = await db.execute_fetchall(
        "SELECT s.wod_parsed AS wod_parsed, COUNT(e.id) AS entries "
        "FROM training_sessions s LEFT JOIN training_entries e ON e.session_id = s.id "
        "WHERE s.id = ? GROUP BY s.id",
        (session_id,),
    )
    if not rows or rows[0]["entries"] or rows[0]["wod_parsed"] is not None:
        logger.warning("manual entry refused for session %s (unknown, has entries, or already armed)", session_id)
        return error_redirect(request, "/training", _("Manual entry cannot be opened for this session."))

    armed = json.dumps({"entries": [], "unmatched": [], "parse_error": "", "dropped": 0, "manual": True})
    cursor = await db.execute(
        "UPDATE training_sessions SET wod_parsed = ? WHERE id = ? AND wod_parsed IS NULL",
        (armed, session_id),
    )
    await db.commit()
    if cursor.rowcount != 1:
        # Why: another request armed it between the read and this write.
        logger.warning("manual entry for session %s lost the arming race", session_id)
        return error_redirect(request, "/training", _("The session changed before manual entry opened."))
    return success_redirect(
        request,
        f"/training/wod/confirm/{session_id}",
        _("Manual entry is ready. Fill in the exercises and save."),
    )


def _training_day(day: str) -> str:
    """The training page opened on one day's dialog."""
    return f"/training?year={day[:4]}&day={day}#training-day-{day}"


def _optional_number(raw, cast, field: str):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        value = cast(raw)
    except ValueError as exc:
        raise TrainingWriteError(422, N_("{field} must be a number"), field=field) from exc
    if value != value or value in (float("inf"), float("-inf")):
        raise TrainingWriteError(422, N_("{field} must be a number"), field=field)
    return value


def _seconds(minutes: float | None) -> float | None:
    return None if minutes is None else float(round(minutes * 60))


@router.post("/training/entry/{entry_id}/edit")
async def edit_entry(request: Request, entry_id: int):
    """Correct one set of a stored session without SQL."""
    form = await request.form()
    db = get_user_db_from_request(request)
    rows = await db.execute_fetchall(
        "SELECT ts.date, te.duration FROM training_entries te JOIN training_sessions ts ON ts.id = te.session_id "
        "WHERE te.id = ?",
        (entry_id,),
    )
    if not rows:
        return error_redirect(request, "/training", _("That set no longer exists."))
    destination = _training_day(rows[0]["date"])
    try:
        set_number = _optional_number(form.get("set_number"), int, "set")
        minutes = _optional_number(form.get("duration_minutes"), float, "time")
        if minutes is not None and not 0 <= minutes <= DURATION_MINUTES_MAX:
            raise TrainingWriteError(
                422, N_("time must be between 0 and {high} minutes"), high=int(DURATION_MINUTES_MAX)
            )
        stored = rows[0]["duration"]
        # Why: converting the two-decimal minutes back would turn a stored 37 s into 37.2 s.
        unchanged = stored is not None and minutes is not None and round(stored / 60, 2) == minutes
        entry = {
            "movement": str(form.get("movement") or ""),
            "set_number": 1 if set_number is None else set_number,
            "reps": _optional_number(form.get("reps"), int, "reps"),
            "weight": _optional_number(form.get("weight"), float, "weight"),
            "duration": stored if unchanged else _seconds(minutes),
            "note": str(form.get("note") or "").strip(),
            "equipment": str(form.get("equipment") or "") or None,
        }
        await update_entry(db, entry_id, entry)
    except TrainingWriteError as exc:
        return error_redirect(request, destination, _("Set not saved: {reason}.").format(reason=exc.localized()))
    return success_redirect(request, destination, _("Set corrected."))


@router.post("/training/entry/{entry_id}/delete")
async def delete_one_entry(request: Request, entry_id: int):
    db = get_user_db_from_request(request)
    try:
        day = await delete_entry(db, entry_id)
    except TrainingWriteError:
        return error_redirect(request, "/training", _("That set no longer exists."))
    return success_redirect(request, _training_day(day), _("Set deleted."))


@router.post("/training/session/{session_id}/delete")
async def delete_session(request: Request, session_id: int):
    db = get_user_db_from_request(request)
    cursor = await db.execute("DELETE FROM training_sessions WHERE id = ?", (session_id,))
    await db.commit()
    if cursor.rowcount == 0:
        return error_redirect(request, "/training", _("Session not deleted: it does not exist."))
    return success_redirect(request, "/training", _("Training session deleted."))
