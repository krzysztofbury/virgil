"""The weekly training schedule the A.N.D.Y. planner reasons about.

This replaces the per-exercise "training protocol" block that used to be fed to
the planner. That block listed prescriptions (`- Goblet Squat (KB): 4x10-12`)
read from `training_exercises`, and it stopped describing reality the moment
training moved from a basement kettlebell program to a CrossFit box: the rows
stayed, the planner kept reading them, and nothing in the UI made the staleness
visible.

A schedule is the smaller and truer thing. The planner needs to know whether
today is a training day and whether the week is on track — not which movements
to prescribe, because the box programs the session.

Stored in `app_settings` rather than in code because this value changes: it went
from Mon/Tue/Wed to Mon/Wed/Fri inside a week of first being written down. A
deploy per revision is the wrong cost for something that volatile, and this box
auto-pulls images unattended.
"""

from datetime import date, timedelta

from app.db import get_setting

# Why: indexed by date.weekday(), so DAY_KEYS[d.weekday()] is d's own key.
DAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY_FULL = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

SETTING_DAYS = "training_days"
SETTING_SWIM = "training_swim_per_week"
# Why: empty, since a "mon,wed,fri" default made the planner reason about a week nobody had set.
DEFAULT_DAYS = ""
DEFAULT_SWIM = "0"
SWIM_PER_WEEK_MAX = 7


def normalize_days(raw: str) -> list[str]:
    """Parse a comma-separated day list into canonical weekday order.

    Accepts `mon`, `Monday`, ` MON ` alike. Unknown tokens and duplicates are
    dropped rather than raising: this value ends up in an LLM prompt, and one
    typo in one field should not cost the planner its entire schedule block.
    """
    seen = {token.strip().lower()[:3] for token in raw.split(",") if token.strip()}
    return [day for day in DAY_KEYS if day in seen]


def parse_swim_per_week(raw: str) -> int:
    """Weekly swim target. Unset, negative or unparseable all mean 0 (no target)."""
    try:
        value = int(str(raw).strip())
    except TypeError, ValueError:
        return 0
    return min(max(value, 0), SWIM_PER_WEEK_MAX)


def format_days(days: list[str]) -> str:
    return ", ".join(DAY_SHORT[DAY_KEYS.index(day)] for day in days)


# Why: tags are the user's own vocabulary (migration 019), so a swim needs no setting or column of its own.
SWIM_TAG = "swim"

# Why: COUNT(DISTINCT te.id), since the tag join repeats an entry once per tag.
# Why: {order} is a slot with two literal callers; str.replace() on "date" would also hit other columns.
_SESSIONS_SQL = """
    SELECT ts.date AS date,
           ts.duration_minutes AS duration_minutes,
           COUNT(DISTINCT te.id) AS entry_count,
           MAX(CASE WHEN t.tag = ? THEN 1 ELSE 0 END) AS has_swim
    FROM training_sessions ts
    LEFT JOIN training_entries te ON te.session_id = ts.id
    LEFT JOIN training_exercises tex ON te.exercise_id = tex.id
    LEFT JOIN exercise_library l ON lower(l.name) = lower(tex.name)
    LEFT JOIN exercise_library_tags t ON t.library_id = l.id
    WHERE ts.date >= ? AND ts.date <= ?
    GROUP BY ts.id
    ORDER BY ts.date {order}
"""


async def _labelled_sessions(db, start: str, end: str, *, newest_first: bool = False, limit: int | None = None):
    """Sessions in [start, end] with the columns _session_label needs.

    One query shape for the week list and for the previous session. A second
    copy of this SQL would drift, and _session_label would then be handed a row
    without has_swim on a path that only runs for an empty week.
    """
    sql = _SESSIONS_SQL.format(order="DESC" if newest_first else "ASC")
    if limit is not None:
        assert limit > 0, f"limit must be positive, got {limit}"
        sql += f" LIMIT {int(limit)}"
    return await db.execute_fetchall(sql, (SWIM_TAG, start, end))


def _session_kind(row) -> str:
    """swim, training, or nothing at all.

    A session with no entries holds only the raw note. It did happen, so calling
    it "training" would be a guess about what it was - the honest label is no
    label, exactly as before this function existed.
    """
    if not row["entry_count"]:
        return ""
    return "swim" if row["has_swim"] else "training"


def _session_label(row) -> str:
    duration = row["duration_minutes"]
    kind = _session_kind(row)
    inner = ", ".join(part for part in (f"{duration} min" if duration else "", kind) if part)
    return f"{row['date']} ({inner})" if inner else str(row["date"])


async def schedule_block(db, target: date) -> str:
    """Build the planner's training context for `target`.

    Three facts, in the order the planner needs them: what the week is supposed
    to look like, whether today is on it, and what has actually been logged.
    """
    days = normalize_days(await get_setting(db, SETTING_DAYS, DEFAULT_DAYS))
    swim = parse_swim_per_week(await get_setting(db, SETTING_SWIM, DEFAULT_SWIM))

    # Why: sport-neutral, as the box decides what a session is and the sport can change.
    plan = f"Training days: {format_days(days)}." if days else "No fixed training days set."
    if swim:
        plan += f" Swimming: {swim}x/week, any day."
    plan += " Everything else is optional."

    weekday = target.weekday()
    on_plan = "a scheduled training day" if DAY_KEYS[weekday] in days else "not a scheduled training day"
    lines = ["--- Training plan ---", plan, f"Today is {DAY_FULL[weekday]} - {on_plan}."]

    # Why: bounded at target too: the planner can run for a past date, which cannot know later sessions.
    monday = target - timedelta(days=weekday)
    week_rows = await _labelled_sessions(db, monday.isoformat(), target.isoformat())
    if week_rows:
        lines.append("Logged this week (since Monday): " + ", ".join(_session_label(r) for r in week_rows) + ".")
    else:
        lines.append("Logged this week (since Monday): nothing yet.")
        # Why: the previous session is named only for an empty week; otherwise it is noise for the planner.
        last_rows = await _labelled_sessions(
            db,
            "0000-01-01",
            (monday - timedelta(days=1)).isoformat(),
            newest_first=True,
            limit=1,
        )
        if last_rows:
            lines.append(f"Last session before this week: {_session_label(last_rows[0])}.")

    if swim:
        swims = sum(1 for r in week_rows if r["has_swim"])
        lines.append(f"Swims this week: {swims} of {swim}.")

    return "\n".join(lines)
