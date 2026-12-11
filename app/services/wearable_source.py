"""Which wearable's row a one-value-per-day reader shows (ADR 0047).

The account's primary source wins; when it has no row for a date, the other
source's whole row is shown instead, never a mix of the two. With no primary
set, Oura comes first, which is what every account read before Garmin existed.
"""

from app.db import get_setting

PRIMARY_SOURCE_SETTING = "wearable_primary_source"
SOURCES = ("oura", "garmin")
SOURCE_NAMES = {"oura": "Oura", "garmin": "Garmin"}
DEFAULT_SOURCE = "oura"


async def primary_source(db) -> str | None:
    """The source the account chose, or None when it chose none."""
    value = await get_setting(db, PRIMARY_SOURCE_SETTING, "")
    return value if value in SOURCES else None


async def effective_primary_source(db) -> str:
    return await primary_source(db) or DEFAULT_SOURCE


def source_order(primary: str) -> tuple[str, ...]:
    return (primary, *(source for source in SOURCES if source != primary))


def pick_row(rows_by_source: dict[str, dict], primary: str) -> dict | None:
    """The first source in preference order that has a row, as that whole row."""
    for source in source_order(primary):
        if source in rows_by_source:
            return rows_by_source[source]
    return None


async def day_row(db, day_iso: str) -> dict | None:
    """The wearable_daily row a page shows for `day_iso`, from one source only."""
    rows = await db.execute_fetchall("SELECT * FROM wearable_daily WHERE date = ?", (day_iso,))
    return pick_row({row["source"]: dict(row) for row in rows}, await effective_primary_source(db))


async def day_rows(db, start_iso: str, end_iso: str) -> list[dict]:
    """One wearable_daily row per date in the range, oldest first, each picked as day_row picks."""
    primary = await effective_primary_source(db)
    by_date: dict[str, dict[str, dict]] = {}
    for row in await db.execute_fetchall(
        "SELECT * FROM wearable_daily WHERE date >= ? AND date <= ? ORDER BY date", (start_iso, end_iso)
    ):
        by_date.setdefault(row["date"], {})[row["source"]] = dict(row)
    return [row for day in sorted(by_date) if (row := pick_row(by_date[day], primary)) is not None]


async def latest_month_row(db) -> dict | None:
    """The newest wearable_monthly row of the primary source, else the newest of the other."""
    for source in source_order(await effective_primary_source(db)):
        rows = await db.execute_fetchall(
            "SELECT * FROM wearable_monthly WHERE source = ? ORDER BY month DESC LIMIT 1", (source,)
        )
        if rows:
            return dict(rows[0])
    return None


async def fallback_note(db, row: dict | None) -> dict | None:
    """Names the shown row's device and the chosen one, when the row is not from the chosen device."""
    primary = await primary_source(db)
    if row is None or primary is None or row["source"] == primary:
        return None
    return {"source": SOURCE_NAMES[row["source"]], "primary": SOURCE_NAMES[primary]}


async def has_several_sources(db) -> bool:
    rows = await db.execute_fetchall("SELECT COUNT(DISTINCT source) AS n FROM wearable_daily")
    return rows[0]["n"] > 1


async def latest_row(db, source: str | None = None) -> dict | None:
    """`source`'s newest wearable_daily row, or with no source the row day_row picks for the newest date."""
    if source is not None:
        rows = await db.execute_fetchall(
            "SELECT * FROM wearable_daily WHERE source = ? ORDER BY date DESC LIMIT 1", (source,)
        )
        return dict(rows[0]) if rows else None
    rows = await db.execute_fetchall("SELECT MAX(date) AS day FROM wearable_daily")
    return await day_row(db, rows[0]["day"]) if rows[0]["day"] else None
