"""Device workouts in the training log (ADR 0049).

`training_device_links` has one row per device workout that reached the
training log: the session it created (`imported`) or joined (`linked`), the
device's data as last synced, and `edited` once the user changed that session.
Deleting the session clears `session_id`, and a row without a session is the
marker that keeps the next sync from bringing the workout back. The rows are
filled by the first sync after this migration, not here.
"""

import aiosqlite


async def up(db: aiosqlite.Connection) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS training_device_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL CHECK(source IN ('oura', 'garmin')),
            source_id TEXT NOT NULL,
            session_id INTEGER UNIQUE REFERENCES training_sessions(id) ON DELETE SET NULL,
            origin TEXT NOT NULL CHECK(origin IN ('imported', 'linked')),
            edited INTEGER NOT NULL DEFAULT 0 CHECK(edited IN (0, 1)),
            date TEXT NOT NULL,
            activity TEXT NOT NULL DEFAULT '',
            start_datetime TEXT,
            end_datetime TEXT,
            duration_minutes INTEGER,
            distance_meters REAL,
            calories REAL,
            intensity TEXT DEFAULT '',
            avg_hr REAL,
            max_hr REAL,
            aerobic_effect REAL,
            anaerobic_effect REAL,
            training_load REAL,
            perceived_effort INTEGER,
            feel INTEGER,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now')),
            UNIQUE(source, source_id)
        )"""
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_training_device_links_date ON training_device_links(date)")
