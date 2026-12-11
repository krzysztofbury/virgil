"""Bound queued Garmin syncs the way migration 028 bounds Oura syncs.

At most one `garmin_sync` waits behind a running one. No Garmin job could be
queued before this migration, so no duplicate has to be reconciled.
"""

import aiosqlite

# Why: see docs/adr/0021-migrations-freeze-their-data.md
_KINDS = ("backup", "garmin_sync", "markdown_export", "oura_sync")
_INDEX_NAME = "idx_jobs_queued_workload_kind"
_KINDS_SQL = ", ".join(f"'{kind}'" for kind in _KINDS)


async def up(db: aiosqlite.Connection) -> None:
    await db.execute(f"DROP INDEX IF EXISTS {_INDEX_NAME}")
    await db.execute(
        f"CREATE UNIQUE INDEX {_INDEX_NAME} ON jobs(kind) WHERE status = 'queued' AND kind IN ({_KINDS_SQL})"
    )
