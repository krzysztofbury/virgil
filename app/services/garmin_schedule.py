"""The hourly Garmin sync and its per-account backoff (#333, part of #57).

The scheduler queues one `garmin_sync` per clock hour for an account whose
Garmin integration is connected, once the account's own minute of the hour
(`sync_minute`) has come, so connected accounts do not all call Garmin at :00. A sync that Garmin throttled or could not
answer backs that account off: its next scheduled sync waits
`backoff_hours(failures)`, twice as long after each failure in a row, up to
`BACKOFF_CAP_HOURS`. A sync that succeeds, a new connection or a disconnect
ends the backoff. A refused token sets the integration to `error`, which
stops the schedule until the account connects again.

The state lives in the account's own settings, so one account's backoff never
delays another account's sync; there is no server-wide pause (owner decision
on #57).
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.db import get_setting, set_setting
from app.services.job_producers import (
    GARMIN_SYNC_JOB_KIND,
    EnqueueResult,
    enqueue_garmin_sync_job,
    scheduled_job_key,
)

SCHEDULE_HOURS = 1
SPREAD_MINUTES = 50
BACKOFF_CAP_HOURS = 24
FAILURES_SETTING = "garmin_sync_failures"
RETRY_AT_SETTING = "garmin_sync_retry_at"


def now() -> datetime:
    return datetime.now(UTC)


def sync_minute(account: str) -> int:
    """The minute of each hour from which the account's scheduled sync is due, the same on every run.

    It falls in the first `SPREAD_MINUTES` of the hour, so a scheduler tick that runs late still finds the
    sync due before the hour ends.
    """
    digest = hashlib.sha256(account.encode()).digest()
    return int.from_bytes(digest[:8], "big") % SPREAD_MINUTES


def backoff_hours(failures: int) -> int:
    """The wait after `failures` failed syncs in a row: 2, 4, 8, 16, then 24 hours."""
    return min(BACKOFF_CAP_HOURS, SCHEDULE_HOURS * 2 ** min(failures, 8))


@dataclass(frozen=True)
class Backoff:
    failures: int
    retry_at: datetime


def _failures(value: str) -> int:
    try:
        return max(0, int(value))
    except ValueError:
        return 0


def _moment(value: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def current_backoff(db, at: datetime | None = None) -> Backoff | None:
    """The account's backoff while its wait lasts, else None."""
    failures = _failures(await get_setting(db, FAILURES_SETTING, "0"))
    if not failures:
        return None
    retry_at = _moment(await get_setting(db, RETRY_AT_SETTING, ""))
    if retry_at is None or retry_at <= (at or now()):
        return None
    return Backoff(failures, retry_at)


async def record_failure(db) -> Backoff:
    """Count one more failed sync in a row and push the next scheduled sync back."""
    failures = _failures(await get_setting(db, FAILURES_SETTING, "0")) + 1
    retry_at = now() + timedelta(hours=backoff_hours(failures))
    await set_setting(db, FAILURES_SETTING, str(failures))
    await set_setting(db, RETRY_AT_SETTING, retry_at.isoformat())
    return Backoff(failures, retry_at)


async def clear_backoff(db) -> None:
    await db.execute("DELETE FROM app_settings WHERE key IN (?, ?)", (FAILURES_SETTING, RETRY_AT_SETTING))
    await db.commit()


async def enqueue_if_due(db, at: datetime, account: str) -> EnqueueResult | None:
    """Queue this hour's sync of the last few days once the account's minute has come, unless Garmin
    is not connected or the account is backing off."""
    from app.services.garmin_sync import ROUTINE_DAYS

    if at.minute < sync_minute(account):
        return None
    rows = await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'garmin'")
    if not rows or rows[0]["status"] != "connected":
        return None
    if await current_backoff(db, at) is not None:
        return None
    return await enqueue_garmin_sync_job(
        db,
        trigger="scheduled",
        days_back=ROUTINE_DAYS,
        idempotency_key=scheduled_job_key(GARMIN_SYNC_JOB_KIND, SCHEDULE_HOURS, now=at),
    )
