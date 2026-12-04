"""Helpers the test modules share, imported as `tests.helpers` only.

conftest.py sets the environment before this module loads, so TMP is the
session's temporary directory.
"""

import os
import re
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

TMP = Path(os.environ["VIRGIL_CENTRAL_DB_PATH"]).parent

TEST_EMAIL = "test@example.com"
TEST_PASSWORD = "test-password-123"  # pragma: allowlist secret - synthetic fixture

_CSRF_META = re.compile(r'<meta name="csrf-token" content="([^"]+)"')


def csrf_token(client: TestClient, path: str = "/signup") -> str:
    """GET a page and extract the CSRF token from its meta tag."""
    resp = client.get(path)
    match = _CSRF_META.search(resp.text)
    assert match, f"No CSRF meta tag on {path}"
    return match.group(1)


def user_db_path() -> Path:
    """Path to the single user DB file created by signup (for direct seeding in tests)."""
    db_files = list((TMP / "users").glob("*.db"))
    assert len(db_files) == 1, f"Expected exactly one user DB, got {db_files}"
    return db_files[0]


def drain_jobs(worker_id: str = "test-worker") -> list:
    """Run every queued job for the test user, the way the scheduler would.

    Paid work left the request path, so a test that captures something and then
    reads the result has to let the worker run in between.
    """
    import asyncio

    import aiosqlite

    from app.services.job_worker import run_jobs_for_user

    path = user_db_path()

    async def opener(_filename):
        db = await aiosqlite.connect(path)
        db.row_factory = aiosqlite.Row
        return db

    async def closer(db):
        await db.close()

    async def scenario():
        control = await opener(path.name)
        ran = []
        try:
            # Why: the worker takes ten jobs at a time, so drain batch after batch.
            for _ in range(20):
                batch = await run_jobs_for_user(
                    control,
                    "test-user",
                    path.name,
                    worker_id=worker_id,
                    max_jobs=10,
                    handler_db_opener=opener,
                    handler_db_closer=closer,
                )
                if not batch.jobs:
                    return ran
                ran.extend(batch.jobs)
            raise AssertionError("drain_jobs: jobs still runnable after 20 batches")
        finally:
            await control.close()

    return asyncio.run(scenario())


def record_provider_calls(monkeypatch) -> list:
    """Every paid provider call goes through litellm.acompletion; record them.

    Patching the library itself, not a name a module imported, so an import
    alias cannot route a request around the check.
    """
    import litellm

    calls = []

    async def recorder(*args, **kwargs):
        calls.append(kwargs.get("model", ""))
        raise AssertionError("a request path called the provider")

    monkeypatch.setattr(litellm, "acompletion", recorder)
    return calls


def stat_value_for_label(html: str, label: str) -> float:
    """Numeric value of a "kg" KPI or grouped personal best.

    Personal bests expose their exercise and heaviest load as data attributes;
    KPIs retain the stat-value/stat-label structure. Both paths read the actual
    rendered page rather than a hand-copied aggregate query against sqlite.
    """
    pb_pattern = re.compile(r'data-pb-exercise="' + re.escape(label) + r'"\s+data-pb-best="([\d,]+(?:\.\d+)?)"')
    pb_match = pb_pattern.search(html)
    if pb_match:
        return float(pb_match.group(1).replace(",", ""))

    pattern = re.compile(
        r'stat-value">([\d,]+(?:\.\d+)?)\s*<small[^>]*>kg</small></div>\s*<div class="stat-label">'
        + re.escape(label)
        + r"</div>"
    )
    match = pattern.search(html)
    assert match, f"no stat-card found for label {label!r}"
    return float(match.group(1).replace(",", ""))


def plain_stat_value_for_label(html: str, label: str) -> float:
    """Same, for a stat-card whose value carries no unit <small> (Sessions, Total Reps).

    The "kg" anchor above cannot read those, which is part of why the Total Reps
    and Sessions KPIs had no assertion anywhere in the suite - dropping their
    query filters entirely left everything green.
    """
    pattern = re.compile(
        r'stat-value">([\d,]+(?:\.\d+)?)\s*</div>\s*<div class="stat-label">' + re.escape(label) + r"</div>"
    )
    match = pattern.search(html)
    assert match, f"no plain stat-card found for label {label!r}"
    return float(match.group(1).replace(",", ""))


def track_porn() -> int:
    """Make Porn the first tracked Freedom habit and return its id.

    The REST API's Freedom calls without ?habit= act on the first tracked habit,
    which is what an account migrated from the No Porn module has.
    """
    from app.services.habits import PRESETS_BY_SLUG

    # Why: the catalog's own Porn habit, so a test reading its labels or slip definition gets the catalog's values.
    porn = PRESETS_BY_SLUG["porn"]
    conn = sqlite3.connect(user_db_path())
    try:
        conn.execute(
            "INSERT OR IGNORE INTO habits (slug, name, slip_label, slip_definition, amount_unit, slip_threshold, "
            "near_miss_label, start_date) VALUES (?, ?, ?, ?, ?, ?, ?, '2026-01-01')",
            tuple(
                porn[key]
                for key in (
                    "slug",
                    "name",
                    "slip_label",
                    "slip_definition",
                    "amount_unit",
                    "slip_threshold",
                    "near_miss_label",
                )
            ),
        )
        conn.execute("UPDATE habits SET tracked = 1, position = -1 WHERE slug = 'porn'")
        conn.commit()
        return conn.execute("SELECT id FROM habits WHERE slug = 'porn'").fetchone()[0]
    finally:
        conn.close()
