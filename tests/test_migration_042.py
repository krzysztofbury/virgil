"""Migration 042: queued Garmin syncs are bounded like Oura's, and work already queued stays."""

import asyncio
import importlib
import re
import sqlite3
from pathlib import Path

import aiosqlite
import pytest

MIGRATIONS = Path(__file__).resolve().parents[1] / "app" / "migrations"
SYNC = '{"days_back":3,"trigger":"manual"}'


def test_a_second_queued_garmin_sync_is_refused_and_queued_work_stays(tmp_path):
    async def scenario():
        db = await aiosqlite.connect(tmp_path / "upgrade.db")
        db.row_factory = aiosqlite.Row
        try:
            for file in sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.py")):
                if int(re.match(r"\d{3}", file.name).group()) > 41:
                    continue
                await importlib.import_module(f"app.migrations.{file.stem}").up(db)
                await db.commit()
            await db.executemany(
                "INSERT INTO jobs(kind, payload_json, idempotency_key) VALUES(?, ?, ?)",
                [
                    ("oura_sync", '{"days_back":30,"trigger":"manual"}', "oura:1"),
                    ("backup", '{"trigger":"manual"}', "b:1"),
                ],
            )
            await db.commit()
            await importlib.import_module("app.migrations.042_bound_queued_garmin_sync").up(db)
            await db.commit()
            await db.execute("INSERT INTO jobs(kind, payload_json) VALUES('garmin_sync', ?)", (SYNC,))
            with pytest.raises(sqlite3.IntegrityError):
                await db.execute("INSERT INTO jobs(kind, payload_json) VALUES('garmin_sync', ?)", (SYNC,))
            with pytest.raises(sqlite3.IntegrityError):
                await db.execute("INSERT INTO jobs(kind, payload_json) VALUES('oura_sync', ?)", (SYNC,))
            return [(row["kind"], row["status"]) for row in await db.execute_fetchall("SELECT kind, status FROM jobs")]
        finally:
            await db.close()

    assert asyncio.run(scenario()) == [("oura_sync", "queued"), ("backup", "queued"), ("garmin_sync", "queued")]
