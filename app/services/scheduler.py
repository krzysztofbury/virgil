import asyncio
import logging
import os
import socket
from datetime import UTC, datetime

from app.central_db import get_active_users, prune_auth_events
from app.db import get_setting, set_setting
from app.services.data_transfer import remove_stale_imports
from app.services.goal_data import purge_deleted_goals
from app.services.job_producers import (
    BACKUP_JOB_KIND,
    OURA_SYNC_JOB_KIND,
    ActiveWorkloadConflictError,
    enqueue_backup_job,
    enqueue_oura_sync_job,
    scheduled_job_key,
)
from app.user_db import close_user_db, open_user_db

logger = logging.getLogger(__name__)

BRIEFING_JOB_KIND = "morning_briefing"
EXPERIMENTS_PER_TICK_MAX = 20
TICK_SECONDS = 60
USERS_PER_TICK_MAX = 100
USERS_CONCURRENT_MAX = 4
SUBSCRIPTIONS_PER_TICK_MAX = 10
SUBSCRIPTIONS_CONCURRENT_MAX = 2
WORKER_ID = f"{socket.gethostname()[:60]}:{os.getpid()}"
_user_offset = 0


def _hours_since(iso_str: str) -> float:
    """Return hours elapsed since an ISO datetime string. Returns inf if empty."""
    if not iso_str:
        return float("inf")
    try:
        then = datetime.fromisoformat(iso_str)
        if then.tzinfo is None:
            then = then.replace(tzinfo=UTC)
        return (datetime.now(UTC) - then).total_seconds() / 3600
    except ValueError, TypeError:
        return float("inf")


async def _enqueue_backup_if_due(db, now: datetime) -> None:
    try:
        if await get_setting(db, "backup_enabled", "1") != "1":
            return
        interval = float(await get_setting(db, "backup_interval_hours", "24"))
        if _hours_since(await get_setting(db, "backup_last_run", "")) < interval:
            return
        result = await enqueue_backup_job(
            db,
            trigger="scheduled",
            idempotency_key=scheduled_job_key(BACKUP_JOB_KIND, interval, now=now),
        )
        if result.created:
            logger.info("Scheduled backup job queued: %d", result.job_id)
    except ActiveWorkloadConflictError:
        logger.info("Scheduled backup is waiting for queued backup work")
    except Exception:
        logger.exception("Failed to enqueue scheduled backup")


async def _enqueue_oura_if_due(db, now: datetime) -> None:
    try:
        if await get_setting(db, "oura_sync_enabled", "0") != "1":
            return
        rows = await db.execute_fetchall("SELECT status FROM integrations WHERE provider = 'oura'")
        if not rows or rows[0]["status"] != "connected":
            return
        interval = float(await get_setting(db, "oura_sync_interval_hours", "6"))
        if _hours_since(await get_setting(db, "oura_sync_last_run", "")) < interval:
            return
        result = await enqueue_oura_sync_job(
            db,
            trigger="scheduled",
            days_back=30,
            idempotency_key=scheduled_job_key(OURA_SYNC_JOB_KIND, interval, now=now),
        )
        if result.created:
            logger.info("Scheduled Oura sync job queued: %d", result.job_id)
    except ActiveWorkloadConflictError:
        logger.info("Scheduled Oura sync is waiting for queued Oura work")
    except Exception:
        logger.exception("Failed to enqueue scheduled Oura sync")


async def _enqueue_garmin_if_due(db, now: datetime, account: str) -> None:
    from app.services.garmin_schedule import enqueue_if_due

    try:
        result = await enqueue_if_due(db, now, account)
        if result is not None and result.created:
            logger.info("Scheduled Garmin sync job queued: %d", result.job_id)
    except ActiveWorkloadConflictError:
        logger.info("Scheduled Garmin sync is waiting for queued Garmin work")
    except Exception:
        logger.exception("Failed to enqueue scheduled Garmin sync")


async def _enqueue_due_summaries(db) -> None:
    """Queue one missing experiment week summary per active experiment.

    Moved off the experiment detail GET: opening a page must not spend money,
    and a page load is not a schedule.
    """
    from app.services.experiment_summary import enqueue_due_summary

    rows = await db.execute_fetchall(
        "SELECT id FROM experiments WHERE status = 'active' ORDER BY id LIMIT ?",
        (EXPERIMENTS_PER_TICK_MAX,),
    )
    for row in rows:
        try:
            job_id = await enqueue_due_summary(db, row["id"])
        except Exception:
            logger.exception("Failed to enqueue a summary for experiment %s", row["id"])
            continue
        if job_id is not None:
            logger.info("Experiment %s week summary job queued: %d", row["id"], job_id)
            # Why: one queued paid job per kind, so the rest wait for the next tick.
            return


async def _enqueue_due_jobs(db, account: str, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    await _enqueue_backup_if_due(db, now)
    await _enqueue_oura_if_due(db, now)
    await _enqueue_garmin_if_due(db, now, account)
    await _enqueue_due_summaries(db)


async def _enqueue_briefing(db, day_iso: str) -> None:
    """Queue the day's briefing. The scheduler never calls a paid provider
    itself: a tick must stay short and must not retry a charge on its own."""
    from app.services.llm_jobs import enqueue_paid_llm_job, paid_llm_job_key

    result = await enqueue_paid_llm_job(
        db,
        BRIEFING_JOB_KIND,
        {"day": day_iso, "trigger": "scheduled", "key_part": day_iso},
        idempotency_key=paid_llm_job_key(BRIEFING_JOB_KIND, "scheduled", day_iso),
    )
    if result.created:
        logger.info("Scheduled morning briefing job queued: %d", result.job_id)


# Why: not before people wake, since Oura sleep data usually lands after the night ends.
BRIEFING_EARLIEST_HOUR = 6
# Why: after a failure, wait rather than call the LLM every 60-second tick.
BRIEFING_RETRY_HOURS = 1.0


def _briefing_due(now: datetime, last_day: str, last_attempt: str) -> bool:
    """Pure gating logic for the scheduled morning briefing."""
    if now.hour < BRIEFING_EARLIEST_HOUR:
        return False
    if last_day == now.date().isoformat():
        return False
    return _hours_since(last_attempt) >= BRIEFING_RETRY_HOURS


async def _check_and_run(db, user_id: str) -> None:
    """Run scheduled work that has not migrated to durable jobs yet."""
    now_iso = datetime.now(UTC).isoformat()

    # Why: even if nothing else is ever deleted, no goal copy outlives the restore window the page promises.
    try:
        await purge_deleted_goals(db)
        await db.commit()
    except Exception:
        await db.rollback()
        logger.exception("Failed to purge expired deleted goals")

    # Why: the handler stamps briefing_last_day only once stored, so an outage retries rather than skipping the day.
    if await get_setting(db, "briefing_enabled", "0") == "1":
        from app.services.llm import llm_available

        last_day = await get_setting(db, "briefing_last_day", "")
        last_attempt = await get_setting(db, "briefing_last_attempt", "")
        if _briefing_due(datetime.now(), last_day, last_attempt) and await llm_available(db):
            await set_setting(db, "briefing_last_attempt", now_iso)
            try:
                await _enqueue_briefing(db, datetime.now().date().isoformat())
            except ActiveWorkloadConflictError:
                logger.info("Scheduled briefing is waiting for queued briefing work")
            except Exception:
                logger.exception("Failed to enqueue scheduled briefing")


def _select_users_for_tick(users: list[dict]) -> list[dict]:
    """Take one bounded rotating slice so no active user is permanently starved."""
    global _user_offset
    if not users:
        _user_offset = 0
        return []
    count = min(len(users), USERS_PER_TICK_MAX)
    start = _user_offset % len(users)
    selected = [users[(start + index) % len(users)] for index in range(count)]
    _user_offset = (start + count) % len(users)
    return selected


async def _run_scheduled_user(user: dict, semaphore: asyncio.Semaphore) -> None:
    from app.services.job_worker import run_jobs_for_user

    async with semaphore:
        user_db = None
        try:
            user_db = await open_user_db(user["db_filename"])
            await _enqueue_due_jobs(user_db, str(user["id"]))
            await run_jobs_for_user(
                user_db,
                user["id"],
                user["db_filename"],
                worker_id=WORKER_ID,
            )
            await _check_and_run(user_db, user["id"])
        except Exception:
            logger.exception("Scheduler failed for user %s", user["email"])
        finally:
            if user_db is not None:
                try:
                    await close_user_db(user_db)
                except Exception:
                    logger.exception("Scheduler failed to close database for user %s", user["email"])


_offsite_task: asyncio.Task | None = None


async def _run_offsite() -> None:
    from app.services.offsite import offsite_tick

    try:
        await offsite_tick()
    except Exception:
        logger.exception("Off-site pass failed")


async def scheduler_tick() -> None:
    """Run one bounded scheduler and durable-worker pass."""
    from app.services.backup import maybe_backup_central
    from app.services.subscriptions import reconcile_due_subscriptions

    users = await get_active_users()
    selected_users = _select_users_for_tick(users)
    if len(users) > len(selected_users):
        logger.warning("Scheduler rotating batch: processing %d of %d users", len(selected_users), len(users))
    semaphore = asyncio.Semaphore(USERS_CONCURRENT_MAX)
    await asyncio.gather(*(_run_scheduled_user(user, semaphore) for user in selected_users))

    try:
        await reconcile_due_subscriptions(
            worker_id=WORKER_ID,
            limit=SUBSCRIPTIONS_PER_TICK_MAX,
            concurrency=SUBSCRIPTIONS_CONCURRENT_MAX,
        )
    except Exception:
        logger.exception("Subscription lifecycle scheduler pass failed")

    # Why: per-user backups never cover the registry; it limits itself to once per 24 hours.
    await maybe_backup_central()

    # Why: events are kept 180 days, so a public login form cannot fill the disk.
    try:
        await prune_auth_events()
    except Exception:
        logger.exception("Pruning auth events failed")

    # Why: an unconfirmed JSON import holds a copy of someone's data.
    try:
        await asyncio.to_thread(remove_stale_imports)
    except Exception:
        logger.exception("Removing stale imports failed")

    # Why: in the background, so an upload on a slow line does not hold up everyone's jobs.
    global _offsite_task
    if _offsite_task is None or _offsite_task.done():
        _offsite_task = asyncio.create_task(_run_offsite())


async def scheduler_loop() -> None:
    """Main scheduler loop. Wakes every TICK_SECONDS and runs one finite tick."""
    logger.info("Scheduler started (tick=%ds)", TICK_SECONDS)
    while True:
        await asyncio.sleep(TICK_SECONDS)
        try:
            await scheduler_tick()
        except Exception:
            logger.exception("Scheduler tick failed")
